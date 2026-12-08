"""隔離復元済み制御DBと外部証跡を読み取りだけで照合する。"""

import hashlib
import json
import os
import secrets
import stat
import zipfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass

from infra.cdc_control.backup import (
    _BLOCK,
    _MAX_ARCHIVE,
    _TABLES,
    BackupReceipt,
    RestoreTarget,
    _canonical_copy,
    _counts,
    _identity,
    _migration,
    _private_archive,
    _read_manifest,
    _require_idle,
    _verify_wire_schema,
)
from infra.cdc_control.config import ControlNames, namespace_identifier
from infra.cdc_control.model import HEX, ControlError, checked

_LIMIT = 128
_FORMAT = "foundation-r-cdc-restore-complete-v1"


@dataclass(frozen=True, slots=True)
class CompletedRestore:
    """管理者の別経路に保管する、復元内容と接続先の読取証跡。"""

    format: str
    origin: str
    origin_oid: int
    target: str
    target_oid: int
    cluster: str
    pg_major: int
    migrator: str
    app: str
    reader: str
    archive_sha256: str
    migration: list
    counts: dict
    digests: dict


def approved_restore(names, archive, receipt, target, authorized_digest):
    """別経路の承認済みハッシュとアーカイブ全原本・復元先を結ぶ。"""
    code = "CONTROL_RESTORE_PROOF_UNVERIFIED"
    try:
        checked(authorized_digest, HEX)
        if (
            not isinstance(receipt, BackupReceipt)
            or not isinstance(target, RestoreTarget)
            or not names.database.startswith(receipt.database + "_restore_")
            or receipt.sha256 != authorized_digest
            or target.database != names.database
            or target.database_oid == receipt.database_oid
            or target.cluster_id != receipt.cluster_id
            or target.pg_major != receipt.pg_major
            or target.role != names.migrator
        ):
            raise ControlError(code)
        with _private_archive(archive) as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != (
                authorized_digest
            ):
                raise ControlError(code)
            handle.seek(0)
            with zipfile.ZipFile(handle, "r") as package:
                tables = _read_manifest(package, receipt, canonical=True)
                digests = {}
                for name in _TABLES:
                    h = hashlib.sha256()
                    size = 0
                    with package.open(name + ".copy") as rows:
                        for block in iter(lambda: rows.read(_BLOCK), b""):
                            h.update(block)
                            size += len(block)
                    entry = tables[name]
                    if (
                        size != entry["bytes"]
                        or h.hexdigest() != (entry["sha256"])
                    ):
                        raise ControlError(code)
                    digests[name] = h.hexdigest()
        return CompletedRestore(
            _FORMAT,
            receipt.database,
            receipt.database_oid,
            target.database,
            target.database_oid,
            target.cluster_id,
            target.pg_major,
            names.migrator,
            names.app,
            names.reader,
            authorized_digest,
            list(receipt.migration),
            receipt.counts,
            digests,
        )
    except Exception:
        raise ControlError(code) from None


def _proof_parent(path):
    """rootから信頼できる実ディレクトリだけを開く。"""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open("/", flags)
    try:
        for name in path.parent.parts[1:]:
            child = os.open(name, flags, dir_fd=directory)
            os.close(directory)
            directory = child
            meta = os.fstat(directory)
            if meta.st_uid not in (0, os.geteuid()) or (
                meta.st_mode & 0o022
                and not (meta.st_uid == 0 and meta.st_mode & stat.S_ISVTX)
            ):
                raise ControlError("CONTROL_RESTORE_PROOF_UNVERIFIED")
        parent = os.fstat(directory)
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise ControlError("CONTROL_RESTORE_PROOF_UNVERIFIED")
        return directory
    except BaseException:
        os.close(directory)
        raise


def write_completed(path, proof):
    """私有証跡を置換せず永続化。同じ内容だけ安全に再試行できる。"""
    code = "CONTROL_RESTORE_PROOF_UNVERIFIED"
    directory = None
    temporary = None
    created = None
    try:
        if (
            not path.is_absolute()
            or ".." in path.parts
            or path.name in ("", ".")
            or not isinstance(proof, CompletedRestore)
        ):
            raise ControlError(code)
        flags = os.O_NOFOLLOW | os.O_CLOEXEC
        directory = _proof_parent(path)
        body = json.dumps(asdict(proof), sort_keys=True).encode("utf-8")
        if not 0 < len(body) <= 16384:
            raise ControlError(code)
        temporary = ".restore-proof-" + secrets.token_hex(16)
        with os.fdopen(
            os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | flags,
                0o600,
                dir_fd=directory,
            ),
            "wb",
        ) as out:
            created = os.fstat(out.fileno())
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        try:
            # 同じdirectory内で、新名だけを原子的に追加する。
            os.link(
                temporary,
                path.name,
                src_dir_fd=directory,
                dst_dir_fd=directory,
                follow_symlinks=False,
            )
        except FileExistsError:
            pass
        with os.fdopen(
            os.open(
                path.name,
                os.O_RDONLY | os.O_NONBLOCK | flags,
                dir_fd=directory,
            ),
            "rb",
        ) as existing:
            meta = os.fstat(existing.fileno())
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_uid != os.geteuid()
                or stat.S_IMODE(meta.st_mode) != 0o600
                or existing.read(len(body) + 1) != body
            ):
                raise ControlError(code)
            os.fsync(existing.fileno())
        os.fsync(directory)
    except Exception:
        raise ControlError(code) from None
    finally:
        if directory is not None:
            try:
                if temporary is not None and created is not None:
                    info = os.stat(
                        temporary, dir_fd=directory, follow_symlinks=False
                    )
                    if (info.st_dev, info.st_ino) == (
                        created.st_dev,
                        created.st_ino,
                    ):
                        os.unlink(temporary, dir_fd=directory)
            except OSError:
                # 最終名は削除しない。失敗時にも別の証跡を置換しない。
                pass
            finally:
                os.close(directory)


def read_completed(path):
    """復元DBから書き替えられない、別経路の管理者証跡だけを読む。"""
    code = "CONTROL_RESTORE_PROOF_UNVERIFIED"
    try:
        with _private_archive(path) as handle:
            blob = handle.read(16385)
        if len(blob) > 16384:
            raise ControlError(code)
        return CompletedRestore(**json.loads(blob))
    except Exception:
        raise ControlError(code) from None


def _matches_row_evidence(conn, expected):
    """同数行の差替えも拒否する。元のbinary COPYと同じ順で読む。"""
    size = 0
    with conn.cursor() as cur:
        for name in _TABLES:
            h = hashlib.sha256()
            with cur.copy(_canonical_copy(name)) as rows:
                for block in rows:
                    size += len(block)
                    if size > _MAX_ARCHIVE:
                        return False
                    h.update(block)
            if h.hexdigest() != expected[name]:
                return False
    return True


def restored_boundary(conn, proof, *, reader, names=None):
    """DB外証跡と、復元対象・内容・役割の現在境界を照合する。"""
    code = "CONTROL_RESTORED_BOUNDARY_UNVERIFIED"
    identity = _identity(conn, code)
    row = conn.execute(
        "SELECT d.datconnlimit, pg_catalog.pg_get_userbyid(d.datdba), "
        "NOT EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity "
        "WHERE datid=d.oid AND pid<>pg_catalog.pg_backend_pid()), "
        "pg_catalog.pg_get_userbyid(n.nspowner) "
        "FROM pg_catalog.pg_database d CROSS JOIN pg_catalog.pg_namespace n "
        "WHERE d.datname=current_database() AND n.nspname='cdc_control'"
    ).fetchone()
    if row is None or row[0] != 1 or row[2] is not True:
        raise ControlError(code)
    try:
        proof = asdict(proof)
        scoped = ControlNames(
            proof["target"], proof["migrator"], proof["app"], proof["reader"]
        )
        origin = namespace_identifier(proof["origin"])
        parts = proof["migration"]
        counts = proof["counts"]
        checked(proof["archive_sha256"], HEX)
        if (
            set(proof)
            != {
                "format",
                "origin",
                "origin_oid",
                "target",
                "target_oid",
                "cluster",
                "pg_major",
                "migrator",
                "app",
                "reader",
                "archive_sha256",
                "migration",
                "counts",
                "digests",
            }
            or proof["format"] != _FORMAT
            or type(proof["origin_oid"]) is not int
            or not 0 < proof["origin_oid"] < 1 << 32
            or type(proof["target_oid"]) is not int
            or not isinstance(origin, str)
            or not scoped.database.startswith(origin + "_restore_")
            or not origin
            or proof["origin_oid"] == identity.database_oid
            or proof["target_oid"] != identity.database_oid
            or proof["cluster"] != identity.cluster_id
            or proof["pg_major"] != identity.pg_major
            or scoped.database != identity.database
            or row[1] != scoped.migrator
            or row[3] != scoped.migrator
            or (names is not None and names != scoped)
            or (reader and identity.role != scoped.reader)
            or not isinstance(parts, list)
            or len(parts) != 2
            or not isinstance(counts, dict)
            or set(counts) != set(_TABLES)
            or any(type(x) is not int or x < 0 for x in counts.values())
            or not isinstance(proof["digests"], dict)
            or set(proof["digests"]) != set(_TABLES)
        ):
            raise ControlError(code)
        for digest in proof["digests"].values():
            checked(digest, HEX)
        _verify_wire_schema(conn)
        actual_origin = conn.execute(
            "SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=%s",
            (origin,),
        ).fetchone()
        if actual_origin != (proof["origin_oid"],):
            raise ControlError(code)
        login = conn.execute(
            "SELECT rolname,rolcanlogin,rolsuper,rolcreaterole,rolcreatedb,"
            "rolreplication,rolbypassrls,rolinherit, EXISTS (SELECT 1 FROM "
            "pg_catalog.pg_auth_members m WHERE m.member=r.oid "
            "OR m.roleid=r.oid) FROM pg_catalog.pg_roles r "
            "WHERE rolname=ANY(%s)",
            (list(scoped.roles),),
        ).fetchall()
        expected = {
            role: role == scoped.reader and reader for role in scoped.roles
        }
        reader_grants = conn.execute(
            "SELECT NOT has_schema_privilege(%s,'cdc_control','CREATE') "
            "AND NOT EXISTS (SELECT 1 FROM unnest(%s::text[]) AS t(name) "
            "WHERE NOT has_table_privilege(%s,'cdc_control.'||name,'SELECT') "
            "OR has_table_privilege(%s,'cdc_control.'||name,"
            "'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'))",
            (scoped.reader, list(_TABLES), scoped.reader, scoped.reader),
        ).fetchone()
        if (
            reader_grants != (True,)
            or len(login) != 3
            or {x[0]: x[1] for x in login} != expected
            or any(any(x[2:]) for x in login)
            or tuple(parts) != _migration(conn)
            or counts != _counts(conn)
            or not _matches_row_evidence(conn, proof["digests"])
        ):
            raise ControlError(code)
    except (KeyError, ValueError, TypeError) as exc:
        if isinstance(exc, ControlError):
            raise
        raise ControlError(code) from None
    return scoped


@contextmanager
def readonly(conn):
    """一つのセッションの同一スナップショット内だけで検査する。"""
    _require_idle(conn)
    with conn.transaction():
        conn.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        )
        yield


class EvidenceGuard:
    """書込ロックを取らず、読取りsessionが継続していると確認する。"""

    def __init__(self, conn):
        self.conn = conn

    def assert_held(self):
        """途中の再接続およびトランザクション終了を拒否する。"""
        if self.conn.closed or int(self.conn.info.transaction_status) != 2:
            raise ControlError("CONTROL_RESTORED_BOUNDARY_UNVERIFIED")


class PinnedIcebergEvidence:
    """照合範囲の実体とheadを固定し、途中のappendも許容しない。"""

    kinds = ("raw", "bronze", "quarantine")

    def __init__(self, storage, guard):
        self.storage = storage
        self.guard = guard
        self.head = {kind: self._current(kind) for kind in self.kinds}

    def _current(self, kind):
        from infra.cdc.generic_storage import _receipt

        self.guard.assert_held()
        if not self.storage._catalog.table_exists(
            self.storage.identifier(kind)
        ):
            return None
        table = self.storage._load(kind, self.guard, create=False)
        return _receipt(table)

    def _unchanged(self, kind):
        if self._current(kind) != self.head[kind]:
            raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")

    def verify(self, kind, saved, guard):
        """確定証跡が固定headの先祖にあることを確認する。"""
        self._unchanged(kind)
        self.storage.verify(kind, saved, guard)
        self._unchanged(kind)

    def replay_deliveries(self, *args, reference):
        """専用の確定Rawから厳密な元配送を読む。"""
        self._unchanged("raw")
        return self.storage.replay_deliveries(*args, reference=reference)

    def assert_present(self, kind, rows, guard, *, reference=None):
        """既知の実体・同じsnapshotだけを照合する。"""
        self._unchanged(kind)
        selected = self.head[kind] if reference is None else reference
        if selected is None:
            raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")
        return self.storage.assert_present(
            kind, rows, guard, reference=selected
        )

    def verify_lsn(self, broker, offset, last_lsn, guard):
        """LSNを別の現行snapshotから混ぜない。"""
        self._unchanged("bronze")
        if self.head["bronze"] is None:
            raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")
        self.storage.verify_lsn(
            broker, offset, last_lsn, guard, reference=self.head["bronze"]
        )

    def compare_final(self):
        """空表・不存在を含め最初と最後に差がないことを確認する。"""
        for kind in self.kinds:
            self._unchanged(kind)


def reconcile(conn, proof, sources, storage, broker):
    """復元済み位置を照合する。再割当て・変更・昇格はしない。"""
    from infra.cdc.generic_contract import BoundaryError
    from infra.cdc.generic_runtime import Ingestor, _committed, _source
    from infra.cdc_control.store import (
        _CP_FIELDS,
        _SOURCE_FIELDS,
        _checkpoint,
    )
    from infra.cdc_control.store import (
        _source as stored_source,
    )

    code = "CONTROL_RESTORED_SCOPE_UNVERIFIED"
    chosen = {source.source_id: source for source in sources}
    if not 0 < len(chosen) == len(sources) <= _LIMIT:
        raise ControlError(code)

    with readonly(conn):
        restored_boundary(conn, proof, reader=True)
        guard = EvidenceGuard(conn)
        state = conn.execute(
            f"SELECT {_SOURCE_FIELDS} FROM cdc_control.cdc_sources "
            "ORDER BY source_id LIMIT %s",
            (_LIMIT + 1,),
        ).fetchall()
        cps = conn.execute(
            f"SELECT {_CP_FIELDS} FROM cdc_control.cdc_partition_checkpoints "
            "ORDER BY source_id,partition LIMIT %s",
            (_LIMIT + 1,),
        ).fetchall()
        if (
            {row[0] for row in state} != set(chosen)
            or {row[0] for row in cps} != set(chosen)
            or len(cps) > _LIMIT
        ):
            raise ControlError(code)
        pending = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cdc_control.cdc_ingest_batches "
            "WHERE phase <> 'kafka_committed')"
        ).fetchone()
        if pending != (False,):
            raise ControlError("CONTROL_RESTORED_PENDING_BATCH")
        registered = {row[0]: stored_source(row) for row in state}
        partition_map = {key: set() for key in chosen}
        for row in cps:
            partition_map[row[0]].add(row[1])
        for key, source in chosen.items():
            if broker.partition_ids(source.topic) != partition_map[key]:
                raise ControlError(code)
        pinned = PinnedIcebergEvidence(storage, guard)
        inspector = Ingestor(sources, None, pinned, None)
        prior = []
        for row in cps:
            cp = _checkpoint(row)
            source = chosen[cp.source_id]
            old = registered[cp.source_id]
            current = broker.describe(source.topic, cp.partition)
            if (
                old.source != _source(source, current)
                or old.status != "active"
            ):
                raise ControlError(code)
            inspector._saved_check(cp, current)
            inspector._iceberg(cp, guard)
            inspector._verify_checkpoint_content(source, current, cp, guard)
            expected = cp.offset + 1
            if not current.low <= expected <= current.high:
                raise BoundaryError("KAFKA_RETENTION_GAP_OR_RESET")
            if _committed(current) != expected:
                raise BoundaryError("KAFKA_CHECKPOINT_DIVERGED")
            prior.append((source, current, cp))
        # 照合中にBrokerや表の境界が変わっていれば成功としない。
        for source, current, cp in prior:
            if broker.describe(source.topic, cp.partition) != current:
                raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")
            inspector._iceberg(cp, guard)
        for key, source in chosen.items():
            if broker.partition_ids(source.topic) != partition_map[key]:
                raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")
        pinned.compare_final()
        return len(prior)


def inspection_broker(settings, group_id):
    """購読なしで、選択Topicの現在の全partitionを別照合する。"""
    from confluent_kafka import TopicCollection

    from infra.cdc.generic_contract import BoundaryError
    from infra.cdc.generic_kafka import KafkaDeliveries, _canonical_topic_id

    class InspectionBroker(KafkaDeliveries):
        """既存の読み取りアダプターへ、範囲の検査だけを足す。"""

        def partition_ids(self, topic):
            """Kafkaが返した正確なTopicのpartition集合を読む。"""
            try:
                info = self._admin.describe_topics(
                    TopicCollection([topic]), request_timeout=self._timeout
                )[topic].result(timeout=self._timeout)
                _canonical_topic_id(info.topic_id)
                ids = [part.id for part in info.partitions]
                if (
                    info.name != topic
                    or not 0 < len(ids) <= _LIMIT
                    or len(set(ids)) != len(ids)
                    or any(
                        type(x) is not int or not 0 <= x < 1 << 31 for x in ids
                    )
                ):
                    raise BoundaryError("TOPIC_ID_UNVERIFIED")
                return set(ids)
            except BoundaryError:
                raise
            except Exception:
                raise BoundaryError("KAFKA_METADATA_UNAVAILABLE") from None

    return InspectionBroker(settings, group_id)
