"""独立DB境界と制御ストアの失敗境界を、外部DBなしで確認。"""

from __future__ import annotations

import io
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from infra.cdc_control import admin, backup
from infra.cdc_control.config import ControlNames, ControlSettings
from infra.cdc_control.model import (
    Batch,
    BatchPhase,
    Checkpoint,
    CheckpointProof,
    ControlError,
    Source,
    TableProof,
    batch_key,
    parse_schema_contract,
)
from infra.cdc_control.store import PostgresControlStore

SOURCE = "a" * 64
BATCH = "b" * 64
UUID1 = "989e5625-bef2-4b2a-8f9b-36bb53771262"
UUID2 = "6251ebf5-c9b5-4148-be48-b02d58c2a873"
RAW = TableProof(UUID1, 10)
BRONZE = TableProof(UUID2, None)


def put_result(conn: MagicMock, row: tuple) -> None:
    """外部DBではなくドライバ境界に固定応答を置く。"""
    conn.execute.return_value.fetchone.return_value = row


class MetadataTests(unittest.TestCase):
    """制御DBに業務行を混ぜない入力契約。"""

    def test_source_identity_and_keys(self):
        """複合主キーを許可し、主キーなしの現行ビューは拒否する。"""
        arguments = (
            SOURCE,
            "logical",
            "任意DB",
            "任意",
            "任意表",
            "test.topic",
            "cluster-id",
            "topic-id",
        )
        src = Source(*arguments, ("id1", "id2"), True, "capture-" + SOURCE)
        self.assertEqual(src.primary_key, ("id1", "id2"))
        self.assertFalse(
            Source(*arguments, (), False, "capture-" + SOURCE).current_state
        )
        for keys in ((), ("id", "id")):
            with self.assertRaisesRegex(ValueError, "CONTROL_KEY_INVALID"):
                Source(*arguments, keys, True, "capture-" + SOURCE)

    def test_deterministic_batch_id(self):
        """範囲やパーティションが違えばIDを共有しない。"""
        original = batch_key(SOURCE, 1, 7, 9)
        self.assertEqual(original, batch_key(SOURCE, 1, 7, 9))
        self.assertNotEqual(original, batch_key(SOURCE, 2, 7, 9))
        self.assertNotEqual(original, batch_key(SOURCE, 1, 8, 9))
        with self.assertRaisesRegex(
            ValueError, "CONTROL_OFFSET_RANGE_INVALID"
        ):
            batch_key(SOURCE, 1, 9, 8)

    def test_control_schema_contains_no_row_value(self):
        """契約は列名、型の指紋、null許可だけを保持する。"""
        good = {"id": {"type_fingerprint": SOURCE, "nullable": False}}
        self.assertIn(SOURCE, parse_schema_contract(good))
        good["id"]["value"] = "arbitrary-row-value"
        with self.assertRaisesRegex(
            ValueError, "CONTROL_SCHEMA_CONTRACT_INVALID"
        ):
            parse_schema_contract(good)

    def test_reserved_database_names(self):
        """既存や標準DBを制御DBとして誤選択しない。"""
        for name in ("lakekeeper", "postgres", "template1", "pg_abc"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ControlNames(database=name)

    def test_runtime_connection_is_private_or_verified(self):
        """非TLSと外部ホストの組合せ、任意のDSNキーを拒否する。"""
        args = (5432, "cdc_example", "cdc_example_app", Path("/run/cdc/pass"))
        ControlSettings("catalog-db", *args)
        with self.assertRaises(ValueError):
            ControlSettings("outside.example", *args)
        ControlSettings("outside.example", *args, "verify-full", Path("/ca"))
        with self.assertRaises(ValueError):
            ControlSettings.from_mapping(
                {
                    "host": "catalog-db",
                    "port": 5432,
                    "database": "cdc_example",
                    "app_role": "cdc_example_app",
                    "password_file": "/run/cdc/pass",
                    "password": "not-a-permitted-key",
                }
            )


class AdminTests(unittest.TestCase):
    """証明できないDB移行・接続規則を止める。"""

    def test_hba_allows_before_reject_and_no_lakekeeper_change(self):
        """CDCだけ許可してから、同じロールの他DB接続を拒否する。"""
        names = ControlNames()
        result = admin.render_hba(names).splitlines()
        self.assertEqual(len(result), 5)
        self.assertIn(names.database, result[1])
        self.assertTrue(result[2].endswith(" reject"))
        self.assertIn(names.database, result[3])
        self.assertTrue(result[4].endswith(" reject"))
        self.assertNotIn("lakekeeper", "\n".join(result))

    def test_missing_hba_stops_before_bootstrap_executes_ddl(self):
        """PUBLIC権限だけでは分離と扱わず、HBAが不明なら中断。"""
        conn = MagicMock()
        conn.autocommit = True
        conn.execute.return_value.fetchall.return_value = []
        with self.assertRaisesRegex(
            ControlError, "CONTROL_HBA_ISOLATION_UNVERIFIED"
        ):
            admin.bootstrap(conn, ControlNames())
        self.assertEqual(conn.execute.call_count, 1)

    def test_migration_refuses_wrong_database_and_role(self):
        """同じインスタンスでも専用DB・専用ロールの組だけ許可。"""
        conn = MagicMock()
        put_result(conn, ("lakekeeper", "lakekeeper"))
        with self.assertRaisesRegex(
            ControlError, "CONTROL_MIGRATION_WRONG_TARGET"
        ):
            admin.apply_migration(conn, ControlNames())
        self.assertEqual(conn.execute.call_count, 1)

    def test_restore_rejects_unknown_objects(self):
        """任意SQLや未知スキーマをアーカイブから持ち込ませない。"""
        receipt = backup.BackupReceipt(
            "cdc_data", SOURCE, (1, SOURCE), {}, "123", 10, 18
        )
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            archive.writestr("evil.sql", "SELECT 1;")
        blob.seek(0)
        with (
            zipfile.ZipFile(blob, "r") as archive,
            self.assertRaisesRegex(ControlError, "CONTROL_ARCHIVE_SCOPE"),
        ):
            backup._read_manifest(archive, receipt)

    def test_diagnostics_requires_known_separate_network(self):
        """不明・重複した診断網を通常の認証境界へ重ねない。"""
        names = ControlNames(diagnostics_subnet="10.100.5.0/28")
        with self.assertRaisesRegex(ControlError, "NETWORK_UNKNOWN"):
            admin.render_hba(names)
        with self.assertRaisesRegex(ControlError, "NETWORK_OVERLAP"):
            admin.render_hba(
                names, occupied_subnets=("10.100.5.0/24", "10.11.0.0/24")
            )
        result = admin.render_hba(
            names, occupied_subnets=("10.12.0.0/24", "10.11.0.0/24")
        ).splitlines()
        self.assertIn(names.reader, result[1])
        self.assertEqual(result[2], "host all all 10.100.5.0/28 reject")

    def test_unproven_active_hba_never_enables_role(self):
        """ファイル上の規則に合格しても実接続が取れないと開放しない。"""
        names = ControlNames()
        conn = MagicMock()
        conn.autocommit = True
        conn.execute.return_value.fetchall.return_value = [
            ("lakekeeper",),
            ("postgres",),
        ]
        with (
            patch.object(admin, "verify_hba"),
            patch.object(admin, "_reload_stamp", return_value=1),
            patch.object(admin, "_server", return_value=("123", 1)),
            patch.object(
                admin, "_owned_role_status", return_value=(True, False)
            ),
            patch.object(admin, "_prepare_probe"),
            patch.object(
                admin,
                "_probe_hba",
                side_effect=ControlError("CONTROL_HBA_ACTIVE_UNVERIFIED"),
            ),
            self.assertRaisesRegex(
                ControlError, "CONTROL_HBA_ACTIVE_UNVERIFIED"
            ),
        ):
            admin.activate_logins(
                conn,
                names,
                probe_connection=MagicMock(),
                role_passwords={role: "synthetic" for role in names.roles},
            )
        issued = [call.args[0] for call in conn.execute.call_args_list]
        self.assertFalse(any(stmt.endswith(" LOGIN") for stmt in issued))
        self.assertIn("NOLOGIN PASSWORD NULL", issued[-1])

    def test_interrupted_live_role_probe_restores_nologin(self):
        """開放後のCtrl-Cでも3ロールの再ロックと期限の復元を行う。"""
        names = ControlNames()
        conn = MagicMock()
        conn.autocommit = True
        conn.execute.return_value.fetchall.return_value = [
            ("lakekeeper",),
            ("postgres",),
        ]
        windows = {
            r: ("infinity", "synthetic-test-window") for r in names.roles
        }
        with (
            patch.object(admin, "verify_hba"),
            patch.object(admin, "_reload_stamp", return_value=1),
            patch.object(admin, "_server", return_value=("123", 1)),
            patch.object(
                admin,
                "_owned_role_status",
                return_value=(True, False),
            ),
            patch.object(admin, "_prepare_probe"),
            patch.object(admin, "_probe_hba"),
            patch.object(admin, "_login_windows", return_value=windows),
            patch.object(admin, "_set_role_login") as set_role,
            patch.object(
                admin, "_probe_accept", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            admin.activate_logins(
                conn,
                names,
                probe_connection=MagicMock(),
                role_passwords={r: "synthetic" for r in names.roles},
            )
        calls = [c.args[1:] for c in set_role.call_args_list]
        self.assertEqual(
            calls,
            [(r, True, "synthetic-test-window") for r in names.roles]
            + [(r, False, "infinity") for r in names.roles],
        )


class StoreTests(unittest.TestCase):
    """フェンスと外部確定証跡が不足した更新を止める。"""

    def setUp(self):
        """専用接続をモックで渡し、実PostgreSQLに接続しない。"""
        self.conn = MagicMock()
        self.conn.__enter__.return_value = self.conn
        self.conn.closed = False
        self.store = PostgresControlStore(lambda: self.conn)
        self.cp = Checkpoint(
            SOURCE, 0, "cluster", "topic", 2, None, None, None, 7
        )

    def test_stale_generation_stops_before_updates(self):
        """別Consumerが確保した世代のチェックポイントを書き換えない。"""
        put_result(self.conn, ("active",))
        with patch.object(
            self.store, "_read_checkpoint", return_value=self.cp
        ):
            with self.assertRaisesRegex(
                ControlError, "CONTROL_STALE_GENERATION"
            ):
                self.store.block_source(SOURCE, 0, 6, "TOPIC_MISMATCH")
        self.assertEqual(self.conn.execute.call_count, 1)

    def test_rejects_phase_jump_and_missing_raw_snapshot(self):
        """Raw、Bronze、DB、Kafkaの順番を省略しない。"""
        with self.assertRaisesRegex(ControlError, "CONTROL_PHASE_INVALID"):
            self.store.advance_batch(
                BATCH, 1, BatchPhase.POLLED, BatchPhase.KAFKA_COMMITTED
            )
        with self.assertRaisesRegex(
            ControlError, "CONTROL_TABLE_PROOF_REQUIRED"
        ):
            self.store.advance_batch(
                BATCH, 1, BatchPhase.POLLED, BatchPhase.RAW_COMMITTED, BRONZE
            )
        self.conn.execute.assert_not_called()

    def test_checkpoint_rejects_storage_identity_change(self):
        """別のIceberg UUIDへ暗黙に進めないことを確認。"""
        bad = Batch(
            BATCH, SOURCE, 0, 7, 3, 7, BatchPhase.BRONZE_COMMITTED, RAW, BRONZE
        )
        with (
            patch.object(self.store, "_load_batch_fenced", return_value=bad),
            patch.object(self.store, "_read_checkpoint", return_value=self.cp),
            self.assertRaisesRegex(
                ControlError,
                "CONTROL_CHECKPOINT_PROOF_MISMATCH",
            ),
        ):
            self.store.checkpoint_batch(
                BATCH, 7, CheckpointProof(None, BRONZE, RAW)
            )
        self.conn.execute.assert_not_called()

    def test_checkpoint_updates_schema_and_phase_in_same_transaction(self):
        """スキーマ指紋だけ先行する状態を作らない。"""
        batch = Batch(
            BATCH, SOURCE, 0, 7, 3, 7, BatchPhase.BRONZE_COMMITTED, RAW, BRONZE
        )
        row = (
            SOURCE,
            0,
            "cluster",
            "topic",
            7,
            None,
            UUID1,
            10,
            UUID2,
            None,
            7,
        )
        put_result(self.conn, row)
        self.conn.execute.return_value.rowcount = 1
        with (
            patch.object(self.store, "_load_batch_fenced", return_value=batch),
            patch.object(self.store, "_read_checkpoint", return_value=self.cp),
        ):
            answer = self.store.checkpoint_batch(
                BATCH,
                7,
                CheckpointProof(None, RAW, BRONZE),
                schema_update=(None, SOURCE, {}),
                partition_schema_update=(None, SOURCE, {}),
            )
        statements = [
            call.args[0] for call in self.conn.execute.call_args_list
        ]
        self.assertEqual(answer.offset, 7)
        self.assertEqual(self.conn.transaction.call_count, 1)
        self.assertIn(
            "UPDATE cdc_control.cdc_partition_checkpoints", statements[0]
        )
        self.assertIn("UPDATE cdc_control.cdc_sources", statements[1])
        self.assertIn("phase='checkpointed'", statements[2])

    def test_identity_conflict_keeps_fenced_source_and_position(self):
        """保存済みIDに照らし、新しいIDやoffsetを登録しない。"""
        put_result(self.conn, ("cluster", "topic", "active"))
        with (
            patch.object(self.store, "_read_checkpoint", return_value=self.cp),
            patch.object(self.store, "_block") as blocked,
        ):
            self.store.record_identity_conflict(
                SOURCE, 0, "cluster", "topic", "cluster", "new-topic"
            )
            blocked.assert_called_once_with(
                self.conn, SOURCE, 0, 7, "CONTROL_TOPIC_IDENTITY_CHANGED"
            )
            with self.assertRaisesRegex(
                ControlError, "CONTROL_IDENTITY_CONFLICT_UNPROVEN"
            ):
                self.store.record_identity_conflict(
                    SOURCE, 0, "cluster", "stale", "cluster", "new-topic"
                )
        self.assertEqual(self.conn.execute.call_count, 2)

    def test_replay_recovery_must_match_entire_pending_range(self):
        """未確定位置の復旧は、保存済みバッチ範囲と完全一致させる。"""
        pending = Batch(
            BATCH, SOURCE, 0, 7, 3, 8, BatchPhase.RAW_COMMITTED, RAW, None
        )
        with (
            patch.object(
                self.store, "_require_generation", return_value=self.cp
            ),
            patch.object(self.store, "_pending", return_value=pending),
            self.assertRaisesRegex(
                ControlError, "CONTROL_REPLAY_PENDING_MISMATCH"
            ),
        ):
            self.store.begin_replay(
                "c" * 64, SOURCE, 0, 7, 3, 7, pending_batch_id=BATCH
            )
        self.conn.execute.assert_not_called()

    def test_claim_only_marks_superseded_batch_replay_unknown(self):
        """別ソース、別partition、運用者履歴、現世代を巻き込まない。"""
        source = MagicMock()
        source.fetchone.return_value = ("cluster", "topic", "active")
        claim = MagicMock()
        claim.fetchone.return_value = (
            SOURCE,
            0,
            "cluster",
            "topic",
            2,
            None,
            None,
            None,
            None,
            None,
            8,
            None,
            None,
        )
        self.conn.execute.side_effect = [
            source,
            claim,
            MagicMock(),
            MagicMock(),
        ]
        cp = self.store.claim_generation(SOURCE, 0, "cluster", "topic", -1)
        self.assertEqual((cp.offset, cp.generation), (2, 8))
        stmt, params = self.conn.execute.call_args.args
        self.assertIn("status='interrupted'", stmt)
        self.assertIn("CDC_REPLAY_TERMINAL_UNVERIFIED", stmt)
        self.assertIn("WHERE source_id=%s AND partition=%s", stmt)
        self.assertIn("generation<%s AND status='running'", stmt)
        self.assertIn("pending_batch_id IS NOT NULL", stmt)
        self.assertEqual(params, (SOURCE, 0, 8))
        self.assertEqual(self.conn.transaction.call_count, 1)

    def test_diagnostic_replay_does_not_write_operator_row(self):
        """保存状態と現在の観測状態を両方返し、成功にはしない。"""
        self.conn.execute.return_value.fetchall.return_value = [
            (
                "e" * 64,
                7,
                0,
                2,
                None,
                "running",
                "unverified",
                "CDC_REPLAY_TERMINAL_UNVERIFIED",
            ),
        ]
        result = self.store.load_replay_runs(SOURCE, 0, limit=5)
        self.assertEqual(result[0].status, "running")
        self.assertEqual(result[0].observed_status, "unverified")
        self.assertEqual(
            result[0].reason_code, "CDC_REPLAY_TERMINAL_UNVERIFIED"
        )
        stmt, params = self.conn.execute.call_args.args
        self.assertTrue(stmt.startswith("SELECT "))
        self.assertEqual(params, (SOURCE, 0, 5))

    def test_writer_lock_scope(self):
        """外部処理の例外は隠さず、後続の誤使用は止める。"""
        put_result(self.conn, (True,))
        guard = None
        with self.assertRaisesRegex(RuntimeError, "synthetic"):
            with self.store.writer_lock() as active:
                guard = active
                guard.assert_held()
                raise RuntimeError("synthetic")
        self.conn.close.assert_called_once()
        with self.assertRaisesRegex(ControlError, "CONTROL_WRITER_LOCK_LOST"):
            guard.assert_held()


if __name__ == "__main__":
    unittest.main()
