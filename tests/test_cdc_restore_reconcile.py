"""復元先照合の読取り境界を合成する。"""

import hashlib
import json
import os
import stat
import tempfile
import unittest
import zipfile
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from infra.cdc.generic_contract import BoundaryError, Source
from infra.cdc.generic_kafka import BrokerPartition
from infra.cdc_control import admin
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
    write_completed,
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


class TestRestoreReaderActivation(unittest.TestCase):
    """証跡の永続化が期限延長より必ず早いことを確認する。"""

    def invoke(self, trace, *, restore=True, fault=None):
        conn = MagicMock()
        conn.autocommit = True
        response = conn.execute.return_value
        response.fetchall.return_value = [("lakekeeper",), ("postgres",)]

        def execute(sql, args=None):
            del args
            if "least" in sql:
                self.assertIn("interval '15 minutes'", sql)
                return SimpleNamespace(fetchone=lambda: ("bounded",))
            return response

        response.fetchone.return_value = (True,)
        conn.execute.side_effect = execute
        windows = {role: ("infinity", "staged") for role in _NAMES.roles}
        attempts = 0

        @contextmanager
        def transaction():
            nonlocal attempts
            attempts += 1
            attempt = attempts
            if attempt == 3 and fault in ("hard-stage", "ambiguous"):
                raise OSError("no administrative connection")
            yield
            if attempt == 2 and fault in ("known-failure", "ambiguous"):
                trace.append("final_commit_not_acknowledged")
                raise OSError("synthetic final commit failure")
            trace.append(("commit", attempt))

        conn.transaction = transaction

        def write(_proof):
            trace.append("proof_attempt")
            if fault == "file":
                raise ControlError("CONTROL_RESTORE_PROOF_UNVERIFIED")
            if fault == "hard-stage":
                raise KeyboardInterrupt
            trace.append("proof_durable")

        def set_login(_, role, auth, until):
            trace.append((role, auth, until))

        with ExitStack() as stack:
            patches = {
                "verify_hba": {},
                "_reload_stamp": {"return_value": 1},
                "_server": {"return_value": ("12345", 1)},
                "_owned_role_status": {"return_value": (True, False)},
                "_prepare_probe": {},
                "_probe_hba": {},
                "_probe_accept": {},
                "_probe_reject": {},
                "_login_windows": {"return_value": windows},
                "_set_role_login": {"side_effect": set_login},
            }
            for name, options in patches.items():
                stack.enter_context(patch.object(admin, name, **options))
            for name in ("readonly", "restored_boundary"):
                stack.enter_context(
                    patch("infra.cdc_control.reconcile." + name)
                )
            scope = (_NAMES.reader,) if restore else _NAMES.roles
            kwargs = {}
            if restore:
                kwargs = {
                    "restored_target_connection": MagicMock(),
                    "restore_proof": CompletedRestore(**_MARK),
                    "write_restore_proof": write,
                }
            admin.activate_logins(
                conn,
                _NAMES,
                probe_connection=MagicMock(return_value=MagicMock()),
                role_passwords={role: "synthetic" for role in scope},
                **kwargs,
            )

    def test_durable_first_and_normal_valid_until_unchanged(self):
        trace = []
        self.invoke(trace)
        self.assertLess(
            trace.index("proof_durable"),
            trace.index((_NAMES.reader, True, "bounded")),
        )
        self.assertNotIn((_NAMES.app, True, "bounded"), trace)
        normal = []
        self.invoke(normal, restore=False)
        self.assertNotIn("proof_durable", normal)
        for role in _NAMES.roles:
            self.assertIn((role, True, "infinity"), normal)

    def test_file_failure_and_hard_stop_only_stage_login(self):
        for fault in ("file", "hard-stage"):
            trace = []
            with self.subTest(fault=fault):
                with self.assertRaises((ControlError, KeyboardInterrupt)):
                    self.invoke(trace, fault=fault)
                self.assertIn((_NAMES.reader, True, "staged"), trace)
                self.assertNotIn((_NAMES.reader, True, "bounded"), trace)
                self.assertNotIn("proof_durable", trace)

    def test_known_and_ambiguous_final_leave_durable_proof(self):
        for fault in ("known-failure", "ambiguous"):
            trace = []
            with self.subTest(fault=fault):
                with self.assertRaisesRegex(
                    ControlError,
                    "CONTROL_RESTORE_READER_OUTCOME_UNVERIFIED"
                    if fault == "ambiguous"
                    else "CONTROL_HBA_ACTIVE_UNVERIFIED",
                ):
                    self.invoke(trace, fault=fault)
                self.assertLess(
                    trace.index("proof_durable"),
                    trace.index("final_commit_not_acknowledged"),
                )
                self.assertIn((_NAMES.reader, True, "bounded"), trace)
                self.assertNotIn((_NAMES.reader, True, "infinity"), trace)
                if fault == "known-failure":
                    self.assertIn((_NAMES.reader, False, "infinity"), trace)

    def test_proof_writer_protects_existing_target_and_exact_retry(self):
        proof = CompletedRestore(**_MARK)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            target = root / "completion.json"
            write_completed(target, proof)
            original = target.stat()
            write_completed(target, proof)
            self.assertEqual(target.stat().st_ino, original.st_ino)
            with self.assertRaises(ControlError):
                write_completed(target, replace(proof, origin_oid=700))
            self.assertEqual(target.stat().st_ino, original.st_ino)
            link = root / "other.json"
            link.symlink_to(target)
            with self.assertRaises(ControlError):
                write_completed(link, proof)
            self.assertTrue(link.is_symlink())
            with self.assertRaises(ControlError):
                write_completed(root, proof)
            public = root / "public"
            public.mkdir(mode=0o755)
            public.chmod(0o755)
            parent_link = public / "link"
            parent_link.symlink_to(root)
            with self.assertRaises(ControlError):
                write_completed(parent_link / "completion.json", proof)
            with self.assertRaises(ControlError):
                write_completed(public / "completion", proof)
            self.assertFalse((public / "completion").exists())

    def test_directory_fsync_is_required_and_failed_attempt_retries(self):
        proof = CompletedRestore(**_MARK)
        sync = os.fsync

        def fail_on_directory(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("synthetic fsync failure")
            sync(fd)

        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "completion.json"
            with patch(
                "infra.cdc_control.reconcile.os.fsync",
                side_effect=fail_on_directory,
            ):
                with self.assertRaises(ControlError):
                    write_completed(target, proof)
            # DB finalization could not run. External proof may safely remain.
            inode = target.stat().st_ino
            write_completed(target, proof)
            self.assertEqual(target.stat().st_ino, inode)
