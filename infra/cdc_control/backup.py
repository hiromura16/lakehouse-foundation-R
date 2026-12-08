"""CDC専用DBのデータだけを論理バックアップ・復旧する管理補助。"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from infra.cdc_control.admin import _TABLE_PRIVILEGES
from infra.cdc_control.config import ControlNames
from infra.cdc_control.model import TOKEN, ControlError, checked

_TABLES = tuple(_TABLE_PRIVILEGES)
_SCHEMA = "cdc_control"
_MAX_ARCHIVE = 1024 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class BackupReceipt:
    """別経路に保存するチェックサムと、復旧後に照合する件数。"""

    database: str
    sha256: str
    migration: tuple[int, str]
    counts: dict[str, int]


def _digest(file: Path) -> str:
    """通常ファイルに対し、サイズを制限しながらダイジェストを取得。"""
    try:
        with os.fdopen(
            os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as handle:
            meta = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_mode & 0o077
                or meta.st_uid != os.geteuid()
                or not 0 < meta.st_size <= _MAX_ARCHIVE
            ):
                raise ControlError("CONTROL_ARCHIVE_INVALID")
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        raise ControlError("CONTROL_ARCHIVE_INVALID") from None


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
    return rows[0]


def _pg_environment(
    pgpass: Path,
    sslmode: str,
    ca: Path | None = None,
) -> dict[str, str]:
    if not pgpass.is_absolute() or ".." in pgpass.parts:
        raise ControlError("CONTROL_BACKUP_SECRET_FILE")
    try:
        s = pgpass.lstat()
    except OSError:
        raise ControlError("CONTROL_BACKUP_SECRET_FILE") from None
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_uid != os.geteuid()
        or stat.S_IMODE(s.st_mode) not in (0o400, 0o600)
    ):
        raise ControlError("CONTROL_BACKUP_SECRET_FILE")
    env = {
        "PATH": os.defpath,
        "PGPASSFILE": str(pgpass),
        "PGSSLMODE": sslmode,
        "PGCONNECT_TIMEOUT": "5",
    }
    if ca is not None:
        env["PGSSLROOTCERT"] = str(ca)
    return env


def _endpoint(
    host: str,
    port: int,
    database: str,
    role: str,
    sslmode: str,
    ca: Path | None,
) -> list[str]:
    if (
        not isinstance(host, str)
        or not 1 <= len(host) <= 253
        or not all(c.isascii() and (c.isalnum() or c in ".-") for c in host)
        or type(port) is not int
        or not 1 <= port <= 65535
        or (
            not (sslmode == "disable" and host == "catalog-db" and ca is None)
            and not (
                sslmode == "verify-full"
                and ca is not None
                and ca.is_absolute()
            )
        )
    ):
        raise ControlError("CONTROL_BACKUP_ENDPOINT_INVALID")
    return [
        "--host",
        host,
        "--port",
        str(port),
        "--dbname",
        database,
        "--username",
        role,
        "--no-password",
    ]


def _run(args: list[str], env: dict[str, str], **kwargs: Any) -> None:
    # libpqや復旧対象からのエラー本文は公開しない。
    try:
        subprocess.run(
            args,
            env=env,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=1800,
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        raise ControlError("CONTROL_LOGICAL_ARCHIVE_FAILED") from None


def backup(
    conn: Any,
    names: ControlNames,
    target: Path,
    *,
    pgpass: Path,
    host: str = "catalog-db",
    port: int = 5432,
    sslmode: str = "disable",
    ca: Path | None = None,
) -> BackupReceipt:
    """readerで、スナップショットと同じ制御データを保存して照合する。"""
    args = _endpoint(host, port, names.database, names.reader, sslmode, ca)
    env = _pg_environment(pgpass, sslmode, ca)
    if not target.is_absolute() or ".." in target.parts:
        raise ControlError("CONTROL_ARCHIVE_PATH_INVALID")
    parent = target.parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise ControlError("CONTROL_ARCHIVE_PATH_INVALID")
    created = False
    try:
        with conn.transaction():
            conn.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            if conn.execute(
                "SELECT current_database(),current_user"
            ).fetchone() != (names.database, names.reader):
                raise ControlError("CONTROL_BACKUP_WRONG_TARGET")
            snapshot = conn.execute(
                "SELECT pg_catalog.pg_export_snapshot()"
            ).fetchone()[0]
            checked(snapshot, TOKEN)
            migration, counts = _migration(conn), _counts(conn)
            with os.fdopen(
                os.open(
                    target,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                    mode=0o600,
                ),
                "wb",
            ) as handle:
                created = True
                _run(
                    [
                        "pg_dump",
                        *args,
                        "--format=custom",
                        "--data-only",
                        "--schema=" + _SCHEMA,
                        "--no-owner",
                        "--no-privileges",
                        "--snapshot=" + snapshot,
                    ],
                    env,
                    stdout=handle,
                )
                handle.flush()
                os.fsync(handle.fileno())
        return BackupReceipt(
            names.database, _digest(target), migration, counts
        )
    except Exception:
        if created:
            target.unlink(missing_ok=True)
        raise


def restore(
    conn: Any,
    origin: ControlNames,
    target: ControlNames,
    archive: Path,
    receipt: BackupReceipt,
    *,
    pgpass: Path,
    confirmed: bool = False,
    host: str = "catalog-db",
    port: int = 5432,
    sslmode: str = "disable",
    ca: Path | None = None,
) -> None:
    """空の専用復旧DBにのみデータを戻す。再生位置の変更はしない。"""
    if (
        confirmed is not True
        or receipt.database != origin.database
        or not target.database.startswith(origin.database + "_restore_")
        or set(receipt.counts) != set(_TABLES)
        or (
            set(target.roles) & set(origin.roles)
            or target.database == origin.database
        )
        or _digest(archive) != receipt.sha256
    ):
        raise ControlError("CONTROL_RESTORE_SCOPE_INVALID")
    args = _endpoint(host, port, target.database, target.migrator, sslmode, ca)
    env = _pg_environment(pgpass, sslmode, ca)
    with conn.transaction():
        if conn.execute(
            "SELECT current_database(),current_user"
        ).fetchone() != (target.database, target.migrator):
            raise ControlError("CONTROL_RESTORE_WRONG_TARGET")
        if _migration(conn) != receipt.migration:
            raise ControlError("CONTROL_RESTORE_SCHEMA_MISMATCH")
        counts = _counts(conn)
        if any(
            v != (1 if k == "schema_migrations" else 0)
            for k, v in counts.items()
        ):
            raise ControlError("CONTROL_RESTORE_TARGET_NOT_EMPTY")

    # スキーマは先に確認済みのmigrationで作る。履歴表自体は上書きしない。
    # 復旧対象は専用空DB。通常DBに対する --clean や --create は使わない。
    # --use-listに渡す復旧リストは終端を明示し、未知のエントリは拒否する。
    with open_archive(archive, receipt.sha256) as handle:
        env = dict(env)
        proc_fd = f"/proc/self/fd/{handle.fileno()}"
        toc = _toc(proc_fd, handle.fileno(), env)
        _restore_archive(toc, args, proc_fd, handle.fileno(), env)

    with conn.transaction():
        if _counts(conn) != receipt.counts:
            raise ControlError("CONTROL_RESTORE_COUNTS_MISMATCH")


def open_archive(file: Path, expected: str) -> Any:
    """検証したファイル記述子を復旧プロセスにも渡す。"""
    handle = os.fdopen(
        os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    )
    try:
        meta = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_mode & 0o077
            or meta.st_uid != os.geteuid()
            or not 0 < meta.st_size <= _MAX_ARCHIVE
            or hashlib.file_digest(handle, "sha256").hexdigest() != expected
        ):
            raise ControlError("CONTROL_ARCHIVE_INVALID")
        handle.seek(0)
        return handle
    except BaseException:
        handle.close()
        raise


def _toc(archive: str, archive_fd: int, env: dict[str, str]) -> list[str]:
    try:
        listing = subprocess.run(
            ["pg_restore", "--list", archive],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
            encoding="utf-8",
            pass_fds=(archive_fd,),
        ).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ControlError("CONTROL_RESTORE_ARCHIVE_LIST_FAILED") from None
    return validate_toc(listing)


def validate_toc(listing: str) -> list[str]:
    """明示した制御表データと障害履歴の採番だけを復旧対象にする。"""
    result: list[str] = []
    seen: set[str] = set()
    for line in listing.splitlines():
        if not line or line.startswith(";"):
            continue
        parts = line.split()
        if (
            len(parts) != 8
            or not parts[0].endswith(";")
            or not all(
                item.isascii() and item.isdigit()
                for item in (parts[0][:-1], parts[1], parts[2])
            )
        ):
            raise ControlError("CONTROL_RESTORE_ARCHIVE_SCOPE")
        kind = tuple(parts[3:5])
        schema, name = parts[5:7]
        if schema != _SCHEMA or name in seen:
            raise ControlError("CONTROL_RESTORE_ARCHIVE_SCOPE")
        if kind == ("TABLE", "DATA") and name in _TABLES:
            seen.add(name)
            if name != "schema_migrations":
                result.append(line)
        elif kind == ("SEQUENCE", "SET") and name == (
            "cdc_failures_failure_id_seq"
        ):
            seen.add(name)
            result.append(line)
        else:
            raise ControlError("CONTROL_RESTORE_ARCHIVE_SCOPE")
    if not set(_TABLES).issubset(seen):
        raise ControlError("CONTROL_RESTORE_ARCHIVE_SCOPE")
    return result


def _restore_archive(
    toc: list[str],
    args: list[str],
    archive: str,
    archive_fd: int,
    env: dict[str, str],
) -> None:
    import tempfile

    with tempfile.TemporaryFile() as selection:
        selection.write(("\n".join(toc) + "\n").encode("utf-8"))
        selection.seek(0)
        selection_fd = selection.fileno()
        _run(
            [
                "pg_restore",
                *args,
                "--data-only",
                "--no-owner",
                "--no-privileges",
                "--single-transaction",
                "--exit-on-error",
                "--use-list",
                f"/proc/self/fd/{selection_fd}",
                archive,
            ],
            env,
            stdout=subprocess.DEVNULL,
            pass_fds=(archive_fd, selection_fd),
        )
