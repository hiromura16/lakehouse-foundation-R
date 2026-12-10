"""試験用の合成値だけを検査し、マーカー自体は報告しない。"""

import io
import json
import unittest
from hashlib import sha256

from tests.integration.sqlserver.cdc_infrastructure_secret_gate import (
    CONNECT_LOG_CHECKPOINTS,
    FIELDS,
    INITIALIZATION_FIELDS,
    GuardedText,
    SecretAudit,
    SyntheticSecretFound,
)


def fixture_gate():
    """実環境を使わない固定ユニットテスト。"""
    return SecretAudit("Aa9!" + "a" * 48, "Aa9!" + "b" * 48, "c" * 48)


class SecretGateTest(unittest.TestCase):
    """肯定、各観測面の不一致とfail-closedを確認する。"""

    def test_smoke_requires_its_rest_and_owned_connect_observations(self):
        """軽い受入も実際の登録と停止前ログの照合を必要とする。"""
        gate = fixture_gate()
        for counters in gate.rest_methods.values():
            counters.update(request=1, response=1)
        gate.connect_logs_seen("before_register", "running")
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_LOG_CHECKPOINT_MISSING$"
        ):
            gate.completeness(smoke=True)
        gate.connect_logs_seen("before_final_down", "running")
        gate.connect_logs_seen("before_connect_restart", "running")
        gate.connect_logs_seen("after_connect_restart", "running")
        gate.completeness(smoke=True)
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_LOG_CHECKPOINT_MISSING$"
        ):
            gate.completeness()

    def test_every_surface_and_redacted_receipt(self):
        """異なる全ての観測種別と固定結果を確認する。"""
        for surface in FIELDS:
            with self.subTest(surface=surface):
                gate = fixture_gate()
                gate.phase = "registered"
                gate.inspect(surface, b"nonsecret", "fixture")
                with self.assertRaisesRegex(
                    SyntheticSecretFound, "^SYNTHETIC_PRIVATE_VALUE_FOUND$"
                ):
                    gate.inspect(
                        surface, b"prefix" + gate.markers[0], "connect"
                    )
                receipt = gate.receipt()
                parsed = json.loads(receipt)
                self.assertIs(parsed[surface], True)
                self.assertEqual(parsed["source_component"], "connect")
                self.assertEqual(parsed["source_phase"], "registered")
                self.assertEqual(parsed["observed"][surface], 2)
                self.assertEqual(
                    parsed["observed_by_phase"]["registered"][surface], 2
                )
                self.assertIsNone(
                    parsed[next(name for name in FIELDS if name != surface)]
                )
                self.assertNotIn(gate.markers[0].decode(), receipt)
                self.assertIs(parsed["github_complete_logs_scanned"], False)

    def test_missing_measurement_fails(self):
        """未計測はゼロ件の証明とみなさない。"""
        gate = fixture_gate()
        for counts in gate.rest_methods.values():
            counts.update(request=1, response=1)
        for checkpoint in CONNECT_LOG_CHECKPOINTS:
            gate.connect_logs_seen(checkpoint, "running")
        for field in INITIALIZATION_FIELDS:
            gate.inspect(field, b"dummy", "fixture")
        for phase in ("registered", "restored"):
            gate.phase = phase
            for field in FIELDS[:-1]:
                gate.inspect(field, b"dummy", "fixture")
        # 同じ種類を別のフェーズで測っても不足分は埋まらない。
        gate.phase = "registered"
        gate.inspect(FIELDS[-1], b"dummy", "fixture")
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_SURFACE_NOT_OBSERVED$"
        ):
            gate.completeness()
        gate.phase = "restored"
        gate.inspect(FIELDS[-1], b"dummy", "fixture")
        gate.completeness()

    def test_missing_owned_connect_checkpoint_fails(self):
        """他のフェーズやログ種別を測っても消去前の観測の代わりにしない。"""
        gate = fixture_gate()
        for phase, fields in (
            ("initialization", INITIALIZATION_FIELDS),
            ("registered", FIELDS),
            ("restored", FIELDS),
        ):
            gate.phase = phase
            for field in fields:
                gate.inspect(field, b"dummy", "fixture")
        for counts in gate.rest_methods.values():
            counts.update(request=1, response=1)
        for checkpoint in CONNECT_LOG_CHECKPOINTS - {"before_cold_down"}:
            gate.connect_logs_seen(checkpoint, "running")
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_LOG_CHECKPOINT_MISSING$"
        ):
            gate.completeness()
        gate.connect_logs_seen("before_cold_down", "running")
        gate.completeness()
        receipt = json.loads(gate.receipt())
        self.assertIs(receipt["live_java_process_environment_scanned"], False)
        self.assertEqual(
            receipt["connect_logs_by_checkpoint"]["before_cold_down"],
            "running",
        )

    def test_only_complete_success_exposes_fixed_digests(self):
        """値ではなく、成功時だけサイズ、形状、SHA-256を出す。"""
        gate = fixture_gate()
        with self.assertRaises(SyntheticSecretFound):
            gate.fingerprints()
        for counts in gate.rest_methods.values():
            counts.update(request=1, response=1)
        for checkpoint in CONNECT_LOG_CHECKPOINTS:
            gate.connect_logs_seen(checkpoint, "running")
        for phase, fields in (
            ("initialization", INITIALIZATION_FIELDS),
            ("registered", FIELDS),
            ("restored", FIELDS),
        ):
            gate.phase = phase
            for field in fields:
                gate.inspect(field, b"dummy", "fixture")
        encoded = gate.fingerprints()
        proof = json.loads(encoded)
        self.assertEqual(proof["schema"], 1)
        self.assertEqual(proof["algorithm"], "sha256")
        self.assertIs(proof["archive_scanned"], False)
        self.assertEqual(
            [row["shape"] for row in proof["markers"]],
            ["sql_prefix_lower_hex_48"] * 2 + ["lower_hex_48"],
        )
        self.assertEqual(
            [row["length_bytes"] for row in proof["markers"]], [52, 52, 48]
        )
        for row, marker in zip(proof["markers"], gate.markers, strict=True):
            self.assertEqual(row["sha256"], sha256(marker).hexdigest())
            self.assertNotIn(marker.decode(), encoded)
        with self.assertRaises(SyntheticSecretFound):
            gate.inspect("stdout_match", gate.markers[0], "fixture")
        with self.assertRaises(SyntheticSecretFound):
            gate.fingerprints()

    def test_restored_stage_output_is_required_before_success(self):
        """復旧検査後の実段階ログが照合されるまでは指紋を作らない。"""
        gate = fixture_gate()
        for counts in gate.rest_methods.values():
            counts.update(request=1, response=1)
        for checkpoint in CONNECT_LOG_CHECKPOINTS:
            gate.connect_logs_seen(checkpoint, "running")
        for phase, fields in (
            ("initialization", INITIALIZATION_FIELDS),
            ("registered", FIELDS),
            ("restored", set(FIELDS) - {"test_log_match"}),
        ):
            gate.phase = phase
            for field in fields:
                gate.inspect(field, b"dummy", "fixture")
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_SURFACE_NOT_OBSERVED$"
        ):
            gate.fingerprints()
        stream = io.StringIO()
        guarded = GuardedText(stream, gate, "stdout_match")
        marker = "CDC_INFRA_PHASE=COLD_RESTORED_PRIVATE_SURFACES_VERIFIED"
        print(marker, file=guarded, flush=True)
        self.assertEqual(stream.getvalue(), marker + "\n")
        self.assertEqual(gate.by_phase["restored"]["test_log_match"], 1)
        self.assertEqual(json.loads(gate.fingerprints())["schema"], 1)

    def test_split_writes_are_checked_before_forwarding(self):
        """分割された機密値や途中のflushを受けてもCIへ渡さない。"""
        gate = fixture_gate()
        target = io.StringIO()
        guard = GuardedText(target, gate, "stdout_match")
        guard.write("safe\n")
        marker = gate.markers[-1].decode()
        guard.write(marker[:9])
        guard.flush()
        self.assertEqual(target.getvalue(), "safe\n")
        with self.assertRaises(SyntheticSecretFound):
            guard.write(marker[9:] + "\n")
        self.assertEqual(target.getvalue(), "safe\n")
