"""CDC専用の保全・復旧を、接続と対象の明示指定で行う。"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import stat
import sys
from dataclasses import asdict
from pathlib import Path

from infra.cdc_control import backup as archive
from infra.cdc_control.config import ControlNames
from infra.cdc_control.model import ControlError


def _write(path: Path, value: object) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise ControlError("CONTROL_RECEIPT_PATH_INVALID")
    parent = path.parent.lstat()
    if (
        not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != os.geteuid()
        or parent.st_mode & 0o077
    ):
        raise ControlError("CONTROL_RECEIPT_PATH_INVALID")
    with os.fdopen(
        os.open(
            path,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
            mode=0o600,
        ),
        "w",
        encoding="utf-8",
    ) as handle:
        json.dump(asdict(value), handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())


def _read(path: Path, kind: type):
    with archive._private_archive(path) as handle:
        data = handle.read(16385)
    if len(data) > 16384:
        raise ControlError("CONTROL_RECEIPT_INVALID")
    values = json.loads(data)
    if kind is archive.BackupReceipt:
        values["migration"] = tuple(values["migration"])
    return kind(**values)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("backup", "inspect-target", "restore")
    )
    defaults = ControlNames()
    for name in ("database", "migrator", "app", "reader"):
        parser.add_argument("--" + name, required=True)
        parser.add_argument(
            "--origin-" + name, default=getattr(defaults, name)
        )
    parser.add_argument("--host", default="catalog-db")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument(
        "--sslmode", required=True, choices=("disable", "verify-full")
    )
    parser.add_argument("--sslrootcert", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--target-proof", type=Path)
    parser.add_argument("--confirm-archive-sha256")
    return parser


def main() -> int:
    """パスワードを端末からのみ受け取り、生のエラーは表示しない。"""
    args = _parser().parse_args()
    try:
        if (
            not sys.stdin.isatty()
            or (
                args.sslmode == "disable"
                and (args.host != "catalog-db" or args.sslrootcert is not None)
            )
            or (
                args.sslmode == "verify-full"
                and (
                    args.sslrootcert is None
                    or not args.sslrootcert.is_absolute()
                )
            )
        ):
            raise ControlError("CONTROL_BACKUP_CONNECTION_INVALID")
        names = ControlNames(
            args.database, args.migrator, args.app, args.reader
        )
        if args.action in ("backup", "restore") and (
            not args.archive or not args.receipt
        ):
            raise ControlError("CONTROL_BACKUP_PATH_REQUIRED")
        if (
            args.action in ("inspect-target", "restore")
            and not args.target_proof
        ):
            raise ControlError("CONTROL_RESTORE_TARGET_PROOF_REQUIRED")

        import psycopg

        options = {
            "host": args.host,
            "port": args.port,
            "dbname": names.database,
            "user": names.reader
            if args.action == "backup"
            else names.migrator,
            "password": getpass.getpass("PostgreSQLパスワード: "),
            "sslmode": args.sslmode,
            "connect_timeout": 5,
        }
        if args.sslrootcert:
            options["sslrootcert"] = str(args.sslrootcert)
        with psycopg.connect(**options) as conn:
            if args.action == "backup":
                _write(args.receipt, archive.backup(conn, names, args.archive))
            elif args.action == "inspect-target":
                _write(
                    args.target_proof,
                    archive.inspect_restore_target(conn, names),
                )
            else:
                receipt = _read(args.receipt, archive.BackupReceipt)
                if args.confirm_archive_sha256 != receipt.sha256:
                    raise ControlError("CONTROL_RESTORE_CONFIRMATION_REQUIRED")
                expected = _read(args.target_proof, archive.RestoreTarget)
                origin = ControlNames(
                    args.origin_database,
                    args.origin_migrator,
                    args.origin_app,
                    args.origin_reader,
                )
                archive.restore(
                    conn,
                    origin,
                    names,
                    args.archive,
                    receipt,
                    expected_target=expected,
                    confirmed=True,
                )
        print("CDC制御DBの操作が完了しました。")
        return 0
    except ControlError as exc:
        print(exc.code)
        return 1
    except Exception:
        print("CONTROL_BACKUP_ADMIN_FAILED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
