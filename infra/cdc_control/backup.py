"""同一の検証済みDB接続でCDC専用メタデータだけを論理保全する。"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from infra.cdc_control.config import ControlNames
from infra.cdc_control.model import HEX, ControlError, bounded, checked

# 外部アーカイブの文字列をSQL識別子の組み立てに使わない。
_TABLES = (
    "schema_migrations",
    "cdc_sources",
    "cdc_partition_checkpoints",
    "cdc_ingest_batches",
    "cdc_source_blocks",
    "cdc_failures",
    "cdc_replay_runs",
)
_SCHEMA = "cdc_control"
_LEGACY_FORMAT = "foundation-r-cdc-control-copy-v1"
_FORMAT = "foundation-r-cdc-control-copy-v2"
_ORDER = {
    "schema_migrations": "version",
    "cdc_sources": 'source_id COLLATE "C"',
    "cdc_partition_checkpoints": 'source_id COLLATE "C",partition',
    "cdc_ingest_batches": 'batch_id COLLATE "C"',
    "cdc_source_blocks": 'source_id COLLATE "C"',
    "cdc_failures": "failure_id",
    "cdc_replay_runs": 'replay_id COLLATE "C"',
}
_WIRE_COLUMNS = {
    "schema_migrations": (
        ("version", "int4"),
        ("checksum", "text"),
        ("applied_at", "timestamptz"),
    ),
    "cdc_sources": (
        ("source_id", "text"),
        ("logical_server", "text"),
        ("source_database", "text"),
        ("source_schema", "text"),
        ("source_table", "text"),
        ("topic", "text"),
        ("cluster_id", "text"),
        ("topic_id", "text"),
        ("primary_key", "_text"),
        ("current_state", "bool"),
        ("capture_generation", "text"),
        ("schema_fingerprint", "text"),
        ("schema_contract", "jsonb"),
        ("status", "text"),
        ("updated_at", "timestamptz"),
    ),
    "cdc_partition_checkpoints": (
        ("source_id", "text"),
        ("partition", "int4"),
        ("cluster_id", "text"),
        ("topic_id", "text"),
        ("applied_offset", "int8"),
        ("last_lsn", "text"),
        ("raw_table_uuid", "uuid"),
        ("raw_snapshot_id", "int8"),
        ("bronze_table_uuid", "uuid"),
        ("bronze_snapshot_id", "int8"),
        ("generation", "int8"),
        ("schema_fingerprint", "text"),
        ("schema_contract", "jsonb"),
        ("updated_at", "timestamptz"),
    ),
    "cdc_ingest_batches": (
        ("batch_id", "text"),
        ("source_id", "text"),
        ("partition", "int4"),
        ("generation", "int8"),
        ("first_offset", "int8"),
        ("last_offset", "int8"),
        ("phase", "text"),
        ("raw_table_uuid", "uuid"),
        ("raw_snapshot_id", "int8"),
        ("bronze_table_uuid", "uuid"),
        ("bronze_snapshot_id", "int8"),
        ("created_at", "timestamptz"),
        ("updated_at", "timestamptz"),
    ),
    "cdc_source_blocks": (
        ("source_id", "text"),
        ("partition", "int4"),
        ("generation", "int8"),
        ("reason_code", "text"),
        ("blocked_at", "timestamptz"),
        ("resolved_at", "timestamptz"),
    ),
    "cdc_failures": (
        ("failure_id", "int8"),
        ("batch_id", "text"),
        ("phase", "text"),
        ("generation", "int8"),
        ("reason_code", "text"),
        ("retryable", "bool"),
        ("occurred_at", "timestamptz"),
        ("resolved_at", "timestamptz"),
    ),
    "cdc_replay_runs": (
        ("replay_id", "text"),
        ("source_id", "text"),
        ("partition", "int4"),
        ("generation", "int8"),
        ("first_offset", "int8"),
        ("last_offset", "int8"),
        ("pending_batch_id", "text"),
        ("status", "text"),
        ("reason_code", "text"),
        ("started_at", "timestamptz"),
        ("finished_at", "timestamptz"),
    ),
}
_MAX_ARCHIVE = 512 * 1024 * 1024
_MAX_META = 16384
_BLOCK = 128 * 1024


@dataclass(frozen=True, slots=True)
class BackupReceipt:
    """別経路に保管するダイジェストと、照合結果の正本。"""

    database: str
    sha256: str
    migration: tuple[int, str]
    counts: dict[str, int]
    cluster_id: str
    database_oid: int
    pg_major: int


@dataclass(frozen=True, slots=True)
class RestoreTarget:
    """管理者が事前に確認した、クラスタ・DB・接続先の組。"""

    database: str
    database_oid: int
    cluster_id: str
    pg_major: int
    role: str
    host: str
    port: int


def _require_idle(conn: Any) -> None:
    if int(conn.info.transaction_status) != 0:
        raise ControlError("CONTROL_BACKUP_CONNECTION_NOT_IDLE")


def _identity(conn: Any, context: str) -> RestoreTarget:
    row = conn.execute(
        "SELECT current_database(),d.oid::bigint,s.system_identifier::text,"
        "(current_setting('server_version_num')::integer / 10000),"
        "current_user "
        "FROM pg_catalog.pg_database AS d "
        "CROSS JOIN pg_catalog.pg_control_system() AS s "
        "WHERE d.datname=current_database()"
    ).fetchone()
    if (
        row is None
        or len(row) != 5
        or str(row[2]).isdigit() is False
        or conn.info.dbname != row[0]
        or conn.info.user != row[4]
    ):
        raise ControlError(context)
    return RestoreTarget(*row, conn.info.host, conn.info.port)


def _counts(conn: Any) -> dict[str, int]:
    return {
        name: conn.execute(
            f"SELECT count(*) FROM cdc_control.{name}"
        ).fetchone()[0]
        for name in _TABLES
    }


def _migration(conn: Any) -> tuple[int, str]:
    rows = conn.execute(
        "SELECT version,checksum FROM cdc_control.schema_migrations "
        "ORDER BY version"
    ).fetchall()
    if len(rows) != 1 or rows[0][0] != 1:
        raise ControlError("CONTROL_RESTORE_SCHEMA_MISMATCH")
    checked(rows[0][1], HEX)
    return rows[0]


def _restore_boundary(conn: Any, names: ControlNames) -> RestoreTarget:
    target = _identity(conn, "CONTROL_RESTORE_WRONG_TARGET")
    if (target.database, target.role) != (names.database, names.migrator):
        raise ControlError("CONTROL_RESTORE_WRONG_TARGET")
    ready = conn.execute(
        "SELECT d.datconnlimit = 1 AND "
        "pg_catalog.pg_get_userbyid(d.datdba) = current_user "
        "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity "
        "WHERE datid=d.oid AND pid<>pg_catalog.pg_backend_pid()) "
        "FROM pg_catalog.pg_database AS d WHERE datname = current_database()"
    ).fetchone()
    locked_roles = conn.execute(
        "SELECT count(*) FROM pg_catalog.pg_roles "
        "WHERE rolname IN (%s,%s) AND NOT rolcanlogin",
        (names.app, names.reader),
    ).fetchone()
    if ready != (True,) or locked_roles != (2,):
        raise ControlError("CONTROL_RESTORE_EXCLUSIVE_REQUIRED")
    return target


def inspect_restore_target(conn: Any, names: ControlNames) -> RestoreTarget:
    """復旧開始前に、専用・単一接続に制限された復旧先を照合する。"""
    try:
        _require_idle(conn)
        with conn.transaction():
            return _restore_boundary(conn, names)
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_RESTORE_INSPECTION_FAILED") from None


@contextmanager
def _private_archive(path: Path) -> Iterator[Any]:
    if not path.is_absolute() or ".." in path.parts:
        raise ControlError("CONTROL_ARCHIVE_PATH_INVALID")
    with os.fdopen(
        os.open(
            path,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        ),
        "rb",
    ) as handle:
        meta = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_mode & 0o077
            or meta.st_uid != os.geteuid()
            or not 0 < meta.st_size <= _MAX_ARCHIVE
        ):
            raise ControlError("CONTROL_ARCHIVE_INVALID")
        yield handle


def _manifest(identity: RestoreTarget, migration: tuple[int, str]) -> dict:
    return {
        "format": _FORMAT,
        "database": identity.database,
        "database_oid": identity.database_oid,
        "cluster_id": identity.cluster_id,
        "pg_major": identity.pg_major,
        "schema": _SCHEMA,
        "migration": list(migration),
    }


def _canonical_copy(name):
    """照合可能な固定順でbinary COPYの原本を得る。"""
    cols = [column for column, _ in _WIRE_COLUMNS[name]]
    if name == "schema_migrations":
        # 移行履歴自体はCOPY FROMせず、復元先で別の時刻に適用される。
        cols.remove("applied_at")
    projection = ",".join(cols)
    return (
        f"COPY (SELECT {projection} FROM cdc_control.{name} "
        f"ORDER BY {_ORDER[name]}) TO STDOUT (FORMAT BINARY)"
    )


def _verify_wire_schema(conn):
    """空表も列名・順序・PG組込み型が固定契約から外れないか検査する。"""
    rows = conn.execute(
        "SELECT c.relname,a.attname,tn.nspname,t.typname "
        "FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid "
        "JOIN pg_catalog.pg_type t ON t.oid=a.atttypid "
        "JOIN pg_catalog.pg_namespace tn ON tn.oid=t.typnamespace "
        "WHERE n.nspname='cdc_control' AND c.relkind='r' "
        "AND c.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped "
        'ORDER BY c.relname COLLATE "C",a.attnum',
        (list(_TABLES),),
    ).fetchall()
    expected = [
        (name, column, "pg_catalog", kind)
        for name in sorted(_WIRE_COLUMNS)
        for column, kind in _WIRE_COLUMNS[name]
    ]
    if rows != expected:
        raise ControlError("CONTROL_RESTORE_SCHEMA_MISMATCH")


def _do_backup(
    conn: Any,
    names: ControlNames,
    handle: Any,
) -> tuple[RestoreTarget, tuple[int, str], dict[str, int]]:
    _require_idle(conn)
    with conn.transaction():
        conn.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        )
        identity = _identity(conn, "CONTROL_BACKUP_WRONG_TARGET")
        if (identity.database, identity.role) != (
            names.database,
            names.reader,
        ):
            raise ControlError("CONTROL_BACKUP_WRONG_TARGET")
        _verify_wire_schema(conn)
        migration, counts = _migration(conn), _counts(conn)
        manifest = _manifest(identity, migration)
        items = {}
        total = 0
        with zipfile.ZipFile(handle, "w", zipfile.ZIP_STORED) as package:
            with conn.cursor() as cur:
                for name in _TABLES:
                    size = 0
                    digest = hashlib.sha256()
                    with (
                        package.open(name + ".copy", "w") as entry,
                        cur.copy(_canonical_copy(name)) as source,
                    ):
                        for chunk in source:
                            size += len(chunk)
                            total += len(chunk)
                            if total > _MAX_ARCHIVE - _MAX_META:
                                raise ControlError("CONTROL_ARCHIVE_TOO_LARGE")
                            digest.update(chunk)
                            entry.write(chunk)
                    items[name] = {
                        "bytes": size,
                        "sha256": digest.hexdigest(),
                        "rows": counts[name],
                    }
            manifest["tables"] = items
            package.writestr(
                "manifest.json", json.dumps(manifest, sort_keys=True)
            )
        handle.flush()
        os.fsync(handle.fileno())
    return identity, migration, counts


def backup(conn: Any, names: ControlNames, target: Path) -> BackupReceipt:
    """readerの単一スナップショットでControl DBだけを保全する。"""
    if not target.is_absolute() or ".." in target.parts:
        raise ControlError("CONTROL_ARCHIVE_PATH_INVALID")
    created = False
    try:
        parent = target.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o077
        ):
            raise ControlError("CONTROL_ARCHIVE_PATH_INVALID")
        with os.fdopen(
            os.open(
                target,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                mode=0o600,
            ),
            "wb",
        ) as handle:
            created = True
            identity, migration, counts = _do_backup(conn, names, handle)
        with _private_archive(target) as archive:
            digest = hashlib.file_digest(archive, "sha256").hexdigest()
        return BackupReceipt(
            names.database,
            digest,
            migration,
            counts,
            identity.cluster_id,
            identity.database_oid,
            identity.pg_major,
        )
    except Exception as exc:
        if created:
            target.unlink(missing_ok=True)
        if isinstance(exc, ControlError):
            raise
        raise ControlError("CONTROL_LOGICAL_BACKUP_FAILED") from None


def _read_manifest(
    package: zipfile.ZipFile, receipt: BackupReceipt, *, canonical=False
) -> dict:
    names = ["manifest.json", *(name + ".copy" for name in _TABLES)]
    if sorted(package.namelist()) != sorted(names):
        raise ControlError("CONTROL_ARCHIVE_SCOPE")
    infos = package.infolist()
    if (
        any(x.compress_type != zipfile.ZIP_STORED for x in infos)
        or sum(x.file_size for x in infos) > _MAX_ARCHIVE
        or package.getinfo("manifest.json").file_size > _MAX_META
    ):
        raise ControlError("CONTROL_ARCHIVE_INVALID")
    manifest = json.loads(package.read("manifest.json"))
    origin = RestoreTarget(
        receipt.database,
        receipt.database_oid,
        receipt.cluster_id,
        receipt.pg_major,
        "",
        "",
        0,
    )
    expected = _manifest(origin, receipt.migration)
    if (
        not canonical
        and isinstance(manifest, dict)
        and manifest.get("format") == _LEGACY_FORMAT
    ):
        expected["format"] = _LEGACY_FORMAT
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {*expected, "tables"}
        or any(manifest[key] != value for key, value in expected.items())
        or not isinstance(manifest["tables"], dict)
        or set(manifest["tables"]) != set(_TABLES)
    ):
        raise ControlError("CONTROL_ARCHIVE_SCOPE")
    for name, entry in manifest["tables"].items():
        if (
            not isinstance(entry, dict)
            or set(entry) != {"bytes", "rows", "sha256"}
            or bounded(entry["bytes"], 1)
            != package.getinfo(name + ".copy").file_size
            or bounded(entry["rows"]) != receipt.counts[name]
        ):
            raise ControlError("CONTROL_ARCHIVE_SCOPE")
        checked(entry["sha256"], HEX)
    return manifest["tables"]


def _load_table(
    curs: Any,
    package: zipfile.ZipFile,
    name: str,
    info: dict,
) -> None:
    # 固定集合の既知の表だけ。アーカイブからSQLを実行しない。
    if name not in _TABLES:
        raise ControlError("CONTROL_ARCHIVE_SCOPE")
    digest = hashlib.sha256()
    size = 0
    with package.open(name + ".copy", "r") as entry:
        if name == "schema_migrations":
            for data in iter(lambda: entry.read(_BLOCK), b""):
                size += len(data)
                digest.update(data)
        else:
            with curs.copy(
                f"COPY cdc_control.{name} FROM STDIN (FORMAT BINARY)"
            ) as out:
                for data in iter(lambda: entry.read(_BLOCK), b""):
                    size += len(data)
                    digest.update(data)
                    out.write(data)
    if size != info["bytes"] or digest.hexdigest() != info["sha256"]:
        raise ControlError("CONTROL_RESTORE_CONTENT_MISMATCH")


def restore(
    conn: Any,
    origin: ControlNames,
    target: ControlNames,
    archive: Path,
    receipt: BackupReceipt,
    *,
    expected_target: RestoreTarget,
    confirmed: bool = False,
) -> None:
    """確認済み空の別DBに単一トランザクションで戻す。"""
    if (
        confirmed is not True
        or receipt.database != origin.database
        or not target.database.startswith(origin.database + "_restore_")
        or set(receipt.counts) != set(_TABLES)
        or set(target.roles) & set(origin.roles)
        or target.database == origin.database
        or expected_target.cluster_id != receipt.cluster_id
        or expected_target.database_oid == receipt.database_oid
        or expected_target.database != target.database
        or expected_target.role != target.migrator
        or expected_target.pg_major != receipt.pg_major
    ):
        raise ControlError("CONTROL_RESTORE_SCOPE_INVALID")
    try:
        _require_idle(conn)
        with _private_archive(archive) as handle:
            if (
                hashlib.file_digest(handle, "sha256").hexdigest()
                != receipt.sha256
            ):
                raise ControlError("CONTROL_ARCHIVE_INVALID")
            handle.seek(0)
            with zipfile.ZipFile(handle, "r") as package:
                tables = _read_manifest(package, receipt)
                _restore_exact(
                    conn, target, expected_target, receipt, package, tables
                )
    except ControlError:
        raise
    except Exception:
        raise ControlError("CONTROL_LOGICAL_RESTORE_FAILED") from None


def _restore_exact(
    conn: Any,
    names: ControlNames,
    expected: RestoreTarget,
    receipt: BackupReceipt,
    package: zipfile.ZipFile,
    tables: dict,
) -> None:
    with conn.transaction():
        if _restore_boundary(conn, names) != expected:
            raise ControlError("CONTROL_RESTORE_WRONG_TARGET")
        for name in _TABLES:
            conn.execute(
                f"LOCK TABLE cdc_control.{name} "
                "IN ACCESS EXCLUSIVE MODE NOWAIT"
            )
        if _restore_boundary(conn, names) != expected:
            raise ControlError("CONTROL_RESTORE_WRONG_TARGET")
        if _migration(conn) != receipt.migration:
            raise ControlError("CONTROL_RESTORE_SCHEMA_MISMATCH")
        if any(
            v != (1 if k == "schema_migrations" else 0)
            for k, v in _counts(conn).items()
        ):
            raise ControlError("CONTROL_RESTORE_TARGET_NOT_EMPTY")
        with conn.cursor() as cur:
            for name in _TABLES:
                _load_table(cur, package, name, tables[name])
        if _counts(conn) != receipt.counts:
            raise ControlError("CONTROL_RESTORE_COUNTS_MISMATCH")
        # setvalはロールバックされないため、トランザクション型RESTARTを使う。
        maximum = conn.execute(
            "SELECT coalesce(max(failure_id),0) FROM cdc_control.cdc_failures"
        ).fetchone()[0]
        next_val = bounded(maximum + 1, 1)
        conn.execute(
            "ALTER SEQUENCE cdc_control.cdc_failures_failure_id_seq "
            f"RESTART WITH {next_val}"
        )
