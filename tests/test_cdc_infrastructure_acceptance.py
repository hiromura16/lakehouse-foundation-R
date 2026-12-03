"""CDC基盤 hosted fixtureの観測器を実Docker・実SQLなしで検査する。"""

import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

EVIDENCE_PATH = (
    Path(__file__).parent
    / "integration/sqlserver/cdc_infrastructure_evidence.py"
)
SPEC = importlib.util.spec_from_file_location(
    "cdc_infrastructure_evidence", EVIDENCE_PATH
)
evidence = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evidence)


def record(*, op="u", database="FixtureStageThree", commit="0001:0002:0003"):
    """厳密な合成ソースとキーだけのテストレコードを作る。"""
    key = {"product_id": "CdcInfrastructureStream"}
    before = key | {"product_name": "original"}
    after = key | {"product_name": "changed"}
    body = {
        "source": {
            "schema": "foundation_r_demo",
            "table": "products",
            "db": database,
            "commit_lsn": commit,
        },
        "op": op,
        "before": before,
        "after": after,
    }
    return f"{json.dumps(key)}\t{json.dumps(body)}\n".encode()


class HostedEvidenceTest(unittest.TestCase):
    """不正な再生や旧JVMをpositiveチェック済みとみなさない。"""

    def test_container_top_requires_pid_and_full_command_rows(self):
        """Mobyが要求するPIDヘッダーを省いた失敗を回帰検査する。"""
        self.assertTrue(
            evidence.process_argv_rows(
                b"    PID COMMAND\n     42 java -jar synthetic.jar\n"
                b"    127 /bin/bash -c synthetic task with arguments\n"
            )
        )
        for invalid in (
            b"COMMAND\njava -jar synthetic.jar\n",
            b"PID COMMAND\n",
            b"PID COMMAND\n42\n",
            b"PID COMMAND\n0 command\n",
        ):
            self.assertFalse(evidence.process_argv_rows(invalid))

    def test_private_log_match_returns_only_fixed_categories(self):
        """完全な合成値のどちらに一致したかだけを返す。"""
        reader = "reader synthetic canary"
        trust = "different TLS synthetic canary"
        for logs, tls, expected in (
            (b"ordinary log", trust, None),
            (b"reader synthetic", trust, None),
            (b"reader synthetic canary", None, "SQL_READER"),
            (b"reader synthetic canary", trust, "SQL_READER"),
            (b"different TLS synthetic canary", trust, "TLS_STORE"),
            (b"different TLS synthetic canary", None, None),
            (f"{reader}\n{trust}".encode(), trust, "BOTH"),
        ):
            self.assertEqual(
                evidence.private_log_match(logs, reader, tls), expected
            )

    def test_tls_private_origin_reports_fixed_labels(self):
        """複数行と未知のログを値なしで識別し、既存検出には影響しない。"""
        tls = "fixture-tls-marker"
        logs = (
            b"cdc-connect | 2026-01-01 00:00:00 INFO first\n"
            b"cdc-connect | key = fixture-tls-marker\n"
            b"cdc-connect | end [io.debezium.jdbc.JdbcConnection]\n"
            b"cdc-connect | [2026-01-01 00:00:00] fixture-tls-marker "
            b"(org.apache.kafka.connect.runtime.Worker:42)\n"
            b"cdc-connect | 2026-01-01 00:00:00 INFO fixture-tls-marker "
            b"[user.private.Logger]\n"
        )
        self.assertEqual(
            evidence.private_log_origins(logs, tls),
            ("DBZ_JDBC", "KAFKA_CONNECT", "UNKNOWN"),
        )
        self.assertEqual(evidence.private_log_origins(logs, "absent"), ())
        self.assertEqual(evidence.private_log_origins(logs, None), ())

    def test_actual_event_and_tombstone(self):
        """実効キー・before・after・commit と tombstone を別々に読む。"""
        encoded = (
            record() + b'{"product_id":"CdcInfrastructureStream"}\tnull\n'
        )
        self.assertEqual(
            evidence.decode_events(encoded, 2),
            [
                (
                    "CdcInfrastructureStream",
                    "u",
                    "original",
                    "changed",
                    "0001:0002:0003",
                ),
                ("CdcInfrastructureStream", "t", None, None, None),
            ],
        )

    def test_unexpected_source_or_empty_commit_never_accepted(self):
        """schemaが正しくても別DB、stream LSN欠落、件数欠落を拒否する。"""
        for payload in (
            record(database="OtherSynthetic"),
            record(commit=None),
            b"",
        ):
            with (
                self.subTest(payload=payload),
                self.assertRaises(evidence.FixtureError),
            ):
                evidence.decode_events(payload, 1)

    def test_old_jvm_can_not_pass(self):
        """JDK21の必要ビルド未満・別major・EAは拒否する。"""
        check = evidence.patched_runtime
        self.assertFalse(check("21.0.13+100"))
        self.assertFalse(check("21.0.13.1+1-LTS"))
        self.assertFalse(check("21.0.13.1+2-ea"))
        self.assertFalse(check("25.0.4+10"))
        self.assertTrue(check("21.0.13.1+2-LTS"))
        self.assertTrue(check("21.0.14+1"))

    def test_comparing_offset_change_alone_is_not_recovery_proof(self):
        """別トランザクションへ進んだoffsetは期待イベントの確定にならない。"""
        old = [{"offset": {"commit_lsn": "0001:0000:0000"}}]
        wrong = [{"offset": {"commit_lsn": "0001:0001:0000"}}]
        correct = [{"offset": {"commit_lsn": "0001:0002:0000"}}]
        runtime = Mock()
        runtime.offsets.side_effect = [old, wrong, correct]

        def try_all(observe, valid, *, seconds):
            """実時間を使わず、同じ順序の証拠を明示して通す。"""
            self.assertEqual(seconds, 75)
            self.assertGreater(
                seconds,
                evidence.CONNECT_OFFSET_FLUSH_SECONDS
                + evidence.CONNECT_OFFSET_FLUSH_TIMEOUT_SECONDS,
            )
            self.assertFalse(valid(observe()))
            self.assertFalse(valid(observe()))
            result = observe()
            self.assertTrue(valid(result))
            return result

        with patch.object(evidence, "poll", try_all):
            selected = evidence.persisted(
                runtime, old, commit="0001:0002:0000"
            )
        self.assertEqual(selected, correct)

    def test_durable_timeout_receipts_are_fixed_without_lsn_values(self):
        """空、未変更、不一致を区別し、どの状態も成功にはしない。"""
        older = [{"offset": {"commit_lsn": "0001"}}]
        for current, label in (
            ([], "ABSENT"),
            (older, "UNCHANGED"),
            ([{"offset": {"commit_lsn": "0003"}}], "DIFFERENT_LSN"),
        ):
            with self.subTest(label=label):
                runtime = Mock()
                runtime.offsets.return_value = current
                output = io.StringIO()

                def expire(observe, exact, *, seconds):
                    self.assertEqual(seconds, 75)
                    self.assertFalse(exact(observe()))
                    raise evidence.FixtureError("OBSERVATION_TIMEOUT")

                with (
                    patch.object(evidence, "poll", expire),
                    redirect_stdout(output),
                    self.assertRaisesRegex(
                        evidence.FixtureError, "^CDC_DURABLE_LSN_TIMEOUT$"
                    ),
                ):
                    evidence.persisted(runtime, older, commit="0002")
                self.assertEqual(
                    output.getvalue(), f"CDC_INFRA_DURABLE_OFFSET={label}\n"
                )

    def test_before_actual_worker_start_keep_broker_and_fence_state(self):
        """未対応のcreate flagや、preflight前のworker開始を再導入しない。"""
        calls = []
        evidence.prepare_and_start_worker(
            lambda *args: calls.append(args),
            lambda: calls.append(("checkpoint",)),
            lambda: calls.append(("private-sql",)),
            "cdc-infrastructure-connect",
        )
        self.assertEqual(
            calls,
            [
                ("checkpoint",),
                (
                    "up",
                    "--no-start",
                    "--no-deps",
                    "--pull",
                    "never",
                    "cdc-infrastructure-connect",
                ),
                ("private-sql",),
                ("start", "cdc-infrastructure-connect"),
            ],
        )
        calls.clear()
        denied = Mock(side_effect=evidence.FixtureError("DENY"))
        with self.assertRaises(evidence.FixtureError):
            evidence.prepare_and_start_worker(
                calls.append,
                denied,
                calls.append,
                "cdc-infrastructure-connect",
            )
        self.assertEqual(calls, [])

    def test_stage_specific_capture_job_destination_is_still_exact(self):
        """CDC基盤が段階2や他のDB・ホストのジョブを起動可能にしない。"""
        stage2 = {"FixtureCdcContract", "FixtureCdcCollision"}
        accepts = evidence.approved_capture_fixture
        for db in stage2:
            self.assertTrue(
                accepts(
                    "localhost", db, cdc_infra=False, stage_two_targets=stage2
                )
            )
            self.assertFalse(
                accepts(
                    "localhost", db, cdc_infra=True, stage_two_targets=stage2
                )
            )
        self.assertTrue(
            accepts(
                "localhost",
                evidence.DATABASE,
                cdc_infra=True,
                stage_two_targets=stage2,
            )
        )
        for host, db, cdc_infra in (
            ("localhost", evidence.DATABASE, False),
            ("localhost", "DifferentSynthetic", True),
            ("sql.example.invalid", evidence.DATABASE, True),
        ):
            self.assertFalse(
                accepts(
                    host, db, cdc_infra=cdc_infra, stage_two_targets=stage2
                )
            )

    def test_snapshot_diagnostics_do_not_forward_trace_or_unknown_values(self):
        """認証情報風のtraceも固定分類にし、任意の状態語を公開しない。"""
        private_sample = "not-for-output synthetic field"
        raw = {
            "connector": {"state": private_sample},
            "tasks": [
                {
                    "state": "FAILED",
                    "trace": "The SELECT permission was denied "
                    + private_sample,
                }
            ],
        }
        state = evidence.worker_receipt(raw)
        self.assertEqual(state, ("UNKNOWN", "FAILED", "SQL_PERMISSION"))
        self.assertNotIn(private_sample, " ".join(state))
        self.assertEqual(
            evidence.worker_receipt(
                {"connector": {"state": "RUNNING"}, "tasks": []}
            ),
            ("RUNNING", "UNKNOWN", "NOT_REPORTED"),
        )
        self.assertEqual(evidence.high_receipt(0), "EMPTY")
        self.assertEqual(evidence.high_receipt(7), "PRESENT")
        self.assertEqual(evidence.high_receipt(None), "UNKNOWN")
        self.assertEqual(
            evidence.console_receipt(
                b"TimeoutException " + private_sample.encode()
            ),
            "CDC_READ_TIMEOUT_AFTER_HIGH",
        )
        self.assertEqual(
            evidence.console_receipt(b"unrecognized option"),
            "CDC_READ_CLI_OPTION_REJECTED",
        )

    def test_synthetic_catalog_acl_is_exact_and_owned_fixture_only(self):
        """2種類の定数SQLと、同じloopbackの所有ラベルだけを受理。"""
        site = "foundation-r-sqlserver-" + "a" * 16
        port = "14333"
        binding = "127.0.0.1:" + port
        image = evidence.SQL_FIXTURE_IMAGE
        good = [True, image, site]
        check = evidence.allows_catalog_fixture
        self.assertTrue(check(good, binding, site, port))
        for other, endpoint in (
            ([False, image, site], binding),
            ([True, image, "old-site"], binding),
            ([True, "some-other-image", site], binding),
            (good, "127.0.0.1:1433"),
            (good, ""),
        ):
            self.assertFalse(check(other, endpoint, site, port))
        self.assertEqual(
            evidence.catalog_fixture_grants(),
            (
                "GRANT SELECT ON OBJECT::[cdc].[change_tables] "
                "TO [fixture_cdc_reader]",
                "GRANT SELECT ON OBJECT::[cdc].[captured_columns] "
                "TO [fixture_cdc_reader]",
            ),
        )

    def test_catalog_acl_requires_exact_delta_and_unchanged_connect(self):
        """CONNECT以外の基線、既存削除、別objectと追加権限を拒否する。"""
        connect = (None, None, 0, 0, 0, "G", "CONNECT")
        extra = (None, None, 0, 0, 0, "G", "CONTROL")
        scoped = evidence.exact_fixture_catalog_acl((23, 32))
        match = evidence.fixture_catalog_acl_matches
        self.assertIsNone(evidence.exact_fixture_catalog_acl((23, 23)))
        self.assertIsNone(evidence.exact_fixture_catalog_acl((23, None)))
        self.assertEqual(
            evidence.fixture_acl_baseline([connect]), "DATABASE_CONNECT"
        )
        self.assertEqual(evidence.fixture_acl_baseline([]), "EMPTY")
        self.assertTrue(match([], [*scoped], scoped))
        self.assertTrue(match([connect], [*scoped, connect], scoped))
        self.assertFalse(match([connect], [*scoped], scoped))
        self.assertFalse(match([extra], [*scoped, extra], scoped))
        self.assertFalse(match([connect], [*scoped, connect, extra], scoped))
        wrong_target = evidence.exact_fixture_catalog_acl((24, 32))
        self.assertFalse(match([connect], [*wrong_target, connect], scoped))

    def test_stream_diagnostics_distinguish_count_order_value_and_lsn(self):
        """同じ合否を維持し、件数、順序、内容、確定位置を分類する。"""
        expected = [
            ("CdcInfrastructureStream", "d", "original", None),
            ("CdcInfrastructureStream", "t", None, None),
        ]
        cursor = "0001:0002:0003"
        observed = [(*expected[0], cursor), (*expected[1], None)]
        runtime = Mock()
        runtime.high_products.return_value = len(expected)
        runtime.events.return_value = observed
        self.assertEqual(evidence.assert_events(runtime, expected), cursor)
        for records, label in (
            ([*observed, observed[-1]], "CDC_EVENT_COUNT_MISMATCH"),
            (list(reversed(observed)), "CDC_EVENT_OPERATION_ORDER_MISMATCH"),
            (
                [(expected[0][0], "d", "private", None, cursor), observed[1]],
                "CDC_EVENT_VALUE_MISMATCH",
            ),
        ):
            with self.subTest(label=label):
                runtime.events.return_value = records
                with self.assertRaisesRegex(
                    evidence.FixtureError, f"^{label}$"
                ):
                    evidence.assert_events(runtime, expected)
        with (
            patch.object(
                evidence,
                "poll",
                side_effect=evidence.FixtureError("OBSERVATION_TIMEOUT"),
            ),
            self.assertRaisesRegex(
                evidence.FixtureError, "^CDC_DURABLE_LSN_TIMEOUT$"
            ),
        ):
            evidence.persisted(runtime, [], commit=cursor)

    def test_malformed_stream_payload_maps_to_fixed_error(self):
        """壊れたJSON、別source、LSNの機密値をエラーに埋め込まない。"""
        for payload, label in (
            (b"extra", "CDC_FORMAT_KEY_VALUE_SEPARATOR"),
            (
                b'{"product_id":"CdcInfrastructureStream"}\tprivate',
                "CDC_FORMAT_JSON",
            ),
            (record(database="Unrelated"), "CDC_FORMAT_SOURCE_SCOPE"),
            (record(commit=None), "CDC_FORMAT_COMMIT_LSN"),
        ):
            with (
                self.subTest(label=label),
                self.assertRaisesRegex(evidence.FixtureError, f"^{label}$"),
            ):
                evidence.decode_events(payload, 1)
