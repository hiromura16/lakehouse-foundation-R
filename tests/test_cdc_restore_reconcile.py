"""復元先照合の読取り境界を合成する。"""

import hashlib
import json
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from infra.cdc.generic_contract import BoundaryError, Source
from infra.cdc.generic_kafka import BrokerPartition
from infra.cdc_control.backup import (
    _TABLES,
    BackupReceipt,
    RestoreTarget,
    _manifest,
)
from infra.cdc_control.config import ControlNames
from infra.cdc_control.model import ControlError
from infra.cdc_control.reconcile import (
    CompletedRestore,
    PinnedIcebergEvidence,
    _matches_row_evidence,
    approved_restore,
    reconcile,
    restored_boundary,
)

_NAMES = ControlNames("ctl_restore_fixture", "migrator", "app", "reader")
_SOURCE = Source(
    "synthetic",
    "demo",
    "test",
    "values",
    (),
    False,
    "synthetic.demo.test.values",
    "capture-" + "a" * 64,
)
_BROKER = BrokerPartition("cluster", "topic_id", _SOURCE.topic, 0, 0, 2, 1)
_MARK = {
    "format": "foundation-r-cdc-restore-complete-v1",
    "origin": "ctl",
    "origin_oid": 21,
    "target": _NAMES.database,
    "target_oid": 22,
    "cluster": "12345",
    "pg_major": 18,
    "migrator": _NAMES.migrator,
    "app": _NAMES.app,
    "reader": _NAMES.reader,
    "archive_sha256": "b" * 64,
    "migration": [1, "a" * 64],
    "counts": {name: 1 for name in _TABLES},
    "digests": {name: "d" * 64 for name in _TABLES},
}


class _Connection:
    """読取り以外の呼び出しがテストを通過しない偽セッション。"""

    def __init__(self):
        self.info = SimpleNamespace(transaction_status=0)
        self.closed = False
        self.trace = []
        self.phase = False

    @contextmanager
    def transaction(self):
        self.info.transaction_status = 2
        try:
            yield
        finally:
            self.info.transaction_status = 0

    def execute(self, sql, args=None):
        self.trace.append(sql)
        if sql.startswith("SET TRANSACTION"):
            assert sql.endswith("REPEATABLE READ, READ ONLY")
            return None
        assert sql.startswith("SELECT"), sql
        del args
        if "FROM cdc_control.cdc_sources " in sql:
            rows = [
                (
                    _SOURCE.source_id,
                    _SOURCE.logical_server,
                    _SOURCE.database,
                    _SOURCE.schema,
                    _SOURCE.table,
                    _SOURCE.topic,
                    "cluster",
                    "topic_id",
                    [],
                    False,
                    _SOURCE.capture_generation,
                    None,
                    None,
                    "active",
                )
            ]
        elif "FROM cdc_control.cdc_partition_checkpoints " in sql:
            rows = [
                (
                    _SOURCE.source_id,
                    0,
                    "cluster",
                    "topic_id",
                    0,
                    None,
                    None,
                    None,
                    None,
                    None,
                    3,
                    None,
                    None,
                )
            ]
        elif "FROM cdc_control.cdc_ingest_batches " in sql:
            rows = [(self.phase,)]
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0])


class TestReadOnlyReconcile(unittest.TestCase):
    """元系を操作できるadapterなしで成功／失敗を証明する。"""

    def setUp(self):
        self.conn = _Connection()
        self.current = _BROKER
        self.broker = SimpleNamespace(
            partition_ids=lambda _: {0},
            describe=lambda *_: self.current,
        )
        self.calls = []
        pin = patch(
            "infra.cdc_control.reconcile.PinnedIcebergEvidence",
            return_value=SimpleNamespace(compare_final=lambda: None),
        )
        pin.start()
        self.addCleanup(pin.stop)
        boundary = patch(
            "infra.cdc_control.reconcile.restored_boundary",
            return_value=_NAMES,
        )
        self.boundary = boundary.start()
        self.addCleanup(boundary.stop)
        for name in ("_iceberg", "_verify_checkpoint_content"):

            def observed(*args, action=name):
                args[-1].assert_held()
                self.calls.append(action)

            worker = patch(
                "infra.cdc.generic_runtime.Ingestor." + name,
                side_effect=observed,
            )
            worker.start()
            self.addCleanup(worker.stop)

    def test_matches_without_subscribing_or_writing(self):
        self.assertEqual(
            reconcile(
                self.conn,
                CompletedRestore(**_MARK),
                (_SOURCE,),
                None,
                self.broker,
            ),
            1,
        )
        self.boundary.assert_called_once_with(
            self.conn, CompletedRestore(**_MARK), reader=True
        )
        self.assertIn("_verify_checkpoint_content", self.calls)
        self.assertEqual(self.conn.info.transaction_status, 0)

    def test_stale_checkpoint_does_not_advance(self):
        self.current = replace(_BROKER, committed=2)
        with self.assertRaisesRegex(
            BoundaryError, "KAFKA_CHECKPOINT_DIVERGED"
        ):
            reconcile(
                self.conn,
                CompletedRestore(**_MARK),
                (_SOURCE,),
                None,
                self.broker,
            )
        self.assertIn("_verify_checkpoint_content", self.calls)

    def test_pending_checkpoint_needs_operator(self):
        self.conn.phase = True
        with self.assertRaisesRegex(ControlError, "CONTROL_RESTORED_PENDING"):
            reconcile(
                self.conn,
                CompletedRestore(**_MARK),
                (_SOURCE,),
                None,
                self.broker,
            )
        self.assertEqual(self.calls, [])

    def test_detects_new_partition_and_metadata_changes(self):
        self.broker.partition_ids = lambda _: {0, 1}
        with self.assertRaisesRegex(ControlError, "CONTROL_RESTORED_SCOPE"):
            reconcile(
                self.conn,
                CompletedRestore(**_MARK),
                (_SOURCE,),
                None,
                self.broker,
            )
        self.broker.partition_ids = lambda _: {0}
        observations = iter((_BROKER, replace(_BROKER, committed=2)))
        self.broker.describe = lambda *_: next(observations)
        with self.assertRaisesRegex(ControlError, "EVIDENCE_CHANGED"):
            reconcile(
                self.conn,
                CompletedRestore(**_MARK),
                (_SOURCE,),
                None,
                self.broker,
            )


class TestRestoreBoundary(unittest.TestCase):
    """完了証跡とロール・DB実体のずれは読取り開始前に止める。"""

    def verify(self, *, proof=_MARK, drift=False, login=True, target_oid=22):
        identity = RestoreTarget(
            _NAMES.database,
            target_oid,
            "12345",
            18,
            _NAMES.reader if login else "admin",
            "test",
            5432,
        )

        def execute(sql, args=None):
            self.assertTrue(sql.startswith("SELECT"))
            if "pg_namespace n" in sql:
                rows = [(1, _NAMES.migrator, True, _NAMES.migrator)]
            elif "WHERE datname=%s" in sql:
                rows = [(21,)]
            elif "pg_roles" in sql:
                rows = [
                    (
                        role,
                        (role == _NAMES.reader and login)
                        or (role == _NAMES.app and drift),
                        *([False] * 7),
                    )
                    for role in _NAMES.roles
                ]
            elif "has_table_privilege" in sql:
                rows = [(True,)]
            else:
                raise AssertionError(sql)
            return SimpleNamespace(
                fetchall=lambda: rows, fetchone=lambda: rows[0]
            )

        with (
            patch(
                "infra.cdc_control.reconcile._identity", return_value=identity
            ),
            patch(
                "infra.cdc_control.reconcile._counts",
                return_value=_MARK["counts"],
            ),
            patch(
                "infra.cdc_control.reconcile._migration",
                return_value=tuple(_MARK["migration"]),
            ),
            patch("infra.cdc_control.reconcile._verify_wire_schema"),
            patch(
                "infra.cdc_control.reconcile._matches_row_evidence",
                return_value=True,
            ),
        ):
            return restored_boundary(
                SimpleNamespace(execute=execute),
                CompletedRestore(**proof) if proof else None,
                reader=login,
                names=_NAMES,
            )

    def test_exact_target_reader_or_pre_activation(self):
        self.assertEqual(self.verify(), _NAMES)
        self.assertEqual(self.verify(login=False), _NAMES)

    def test_wrong_target_forged_marker_and_open_app_rejected(self):
        for override in (
            {"target_oid": 21},
            {"proof": {**_MARK, "archive_sha256": "not-a-hash"}},
            {"proof": {**_MARK, "origin_oid": 31}},
            {"proof": {}},
            {"drift": True},
        ):
            with self.subTest(override=override):
                with self.assertRaisesRegex(
                    ControlError, "CONTROL_RESTORED_BOUNDARY_UNVERIFIED"
                ):
                    self.verify(**override)


class TestAuthorizedEvidence(unittest.TestCase):
    """管理者承認のハッシュ、同数行の差替え、Iceberg headを検査する。"""

    def test_backup_archive_binding_and_legacy_rejected_for_audit(self):
        target = RestoreTarget(
            _NAMES.database, 22, "12345", 18, _NAMES.migrator, "test", 5432
        )
        origin = RestoreTarget(
            "ctl", 21, "12345", 18, "old-reader", "test", 5432
        )
        migration = (1, "a" * 64)
        with tempfile.TemporaryDirectory() as folder:
            for legacy in (False, True):
                path = Path(folder) / str(legacy)
                manifest = _manifest(origin, migration)
                if legacy:
                    manifest["format"] = "foundation-r-cdc-control-copy-v1"
                item = b"test synthetic rows"
                h = hashlib.sha256(item).hexdigest()
                manifest["tables"] = {
                    name: {"bytes": len(item), "sha256": h, "rows": 1}
                    for name in _TABLES
                }
                with zipfile.ZipFile(path, "w") as handle:
                    for name in _TABLES:
                        handle.writestr(name + ".copy", item)
                    handle.writestr("manifest.json", json.dumps(manifest))
                path.chmod(0o600)
                sha = hashlib.sha256(path.read_bytes()).hexdigest()
                receipt = BackupReceipt(
                    "ctl", sha, migration, _MARK["counts"], "12345", 21, 18
                )
                with self.assertRaisesRegex(
                    ControlError, "CONTROL_RESTORE_PROOF_UNVERIFIED"
                ):
                    approved_restore(_NAMES, path, receipt, target, "e" * 64)
                if legacy:
                    with self.assertRaisesRegex(
                        ControlError, "CONTROL_RESTORE_PROOF_UNVERIFIED"
                    ):
                        approved_restore(_NAMES, path, receipt, target, sha)
                else:
                    result = approved_restore(
                        _NAMES, path, receipt, target, sha
                    )
                    self.assertEqual(result.archive_sha256, sha)
                    self.assertEqual(set(result.digests.values()), {h})

    def test_same_count_changed_binary_row_hash_rejected(self):
        observed = [b"stable binary framing", b"expected row"]
        expected = {
            n: hashlib.sha256(b"".join(observed)).hexdigest() for n in _TABLES
        }

        @contextmanager
        def copy_out(sql):
            self.assertIn("ORDER BY", sql)
            self.assertTrue(sql.startswith("COPY (SELECT "))
            yield observed

        @contextmanager
        def cursor():
            yield SimpleNamespace(copy=copy_out)

        conn = SimpleNamespace(cursor=cursor)
        self.assertTrue(_matches_row_evidence(conn, expected))
        observed[-1] = b"mutated row!"
        self.assertFalse(_matches_row_evidence(conn, expected))

    def test_iceberg_empty_quarantine_and_concurrent_append(self):
        from infra.cdc.generic_storage import Receipt

        calls = []
        heads = {"raw": 1, "bronze": 2, "quarantine": None}

        def load(kind, *_args, **_kwargs):
            snap = heads[kind]
            return SimpleNamespace(
                metadata=SimpleNamespace(table_uuid=kind),
                current_snapshot=lambda: (
                    None if snap is None else SimpleNamespace(snapshot_id=snap)
                ),
            )

        storage = SimpleNamespace(
            _catalog=SimpleNamespace(table_exists=lambda _: True),
            identifier=lambda kind: kind,
            _load=load,
            assert_present=lambda *args, **kwargs: calls.append(kwargs),
            verify_lsn=lambda *args, **kwargs: calls.append(kwargs),
        )
        guard = SimpleNamespace(assert_held=lambda: None)
        pinned = PinnedIcebergEvidence(storage, guard)
        pinned.assert_present("quarantine", [], guard)
        pinned.verify_lsn(_BROKER, 0, None, guard)
        self.assertEqual(
            calls,
            [
                {"reference": Receipt("quarantine", None)},
                {"reference": Receipt("bronze", 2)},
            ],
        )
        heads["bronze"] = 3
        with self.assertRaisesRegex(ControlError, "EVIDENCE_CHANGED"):
            pinned.compare_final()
