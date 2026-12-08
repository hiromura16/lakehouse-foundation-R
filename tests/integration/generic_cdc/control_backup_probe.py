"""製品のControl DB論理保存・復元を使い捨てPGで実行する。"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen
from os import open as open_file
from pathlib import Path

import psycopg
from psycopg import sql

from infra.cdc_control.admin import activate_logins, apply_migration, bootstrap
from infra.cdc_control.backup import (
    BackupReceipt,
    backup,
    inspect_restore_target,
    restore,
)
from infra.cdc_control.config import ControlNames

_STAGE = Path("/run/generic-cdc-bootstrap")
_ARCHIVE = _STAGE / "control-backup.bin"
_RECEIPT = _STAGE / "control-receipt.json"
_ORIGINAL = ControlNames()
_TARGET = ControlNames(
    database="foundation_r_cdc_control_restore_check",
    migrator="foundation_r_cdc_restore_migrator",
    app="foundation_r_cdc_restore_app",
    reader="foundation_r_cdc_restore_reader",
)


def _connect(database: str, role: str, password: str):
    return psycopg.connect(
        host="catalog-db",
        dbname=database,
        user=role,
        password=password,
        sslmode="disable",
        connect_timeout=5,
        autocommit=True,
    )


def _secret(name: str) -> str:
    return (_STAGE / (name + ".password")).read_text().strip()


def _admin_secret() -> str:
    fields = dict(
        row.split("=", 1)
        for row in (_STAGE / "site.env").read_text().splitlines()
        if "=" in row
    )
    return fields["CATALOG_DB_PASSWORD"]


def backup_control() -> None:
    """Readerの単一接続から制御DBを保存する。"""
    with _connect(
        _ORIGINAL.database, _ORIGINAL.reader, _secret("control-reader")
    ) as conn:
        receipt = backup(conn, _ORIGINAL, _ARCHIVE)
    if any(
        receipt.counts.get(name, 0) <= 0
        for name in (
            "cdc_sources",
            "cdc_partition_checkpoints",
            "cdc_ingest_batches",
        )
    ):
        raise ValueError("FIXTURE_BACKUP_OBSERVATION_MISSING")
    fd = open_file(_RECEIPT, O_WRONLY | O_CREAT | O_EXCL, 0o600)
    with fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(asdict(receipt), stream)


def restore_control() -> None:
    """別の空DBだけに復元し、その後に隔離したappの接続を解放する。"""
    fields = json.loads(_RECEIPT.read_text(encoding="utf-8"))
    fields["migration"] = tuple(fields["migration"])
    receipt = BackupReceipt(**fields)
    passwords = {
        getattr(_TARGET, role): _secret("restore-" + role)
        for role in ("app", "migrator", "reader")
    }
    with _connect("postgres", "lakekeeper", _admin_secret()) as admin:
        bootstrap(admin, _TARGET, restore_target=True)
        for role, password in passwords.items():
            admin.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
        activate_logins(
            admin,
            _TARGET,
            probe_connection=_connect,
            role_passwords={_TARGET.migrator: passwords[_TARGET.migrator]},
            migrator_only=True,
        )
    with _connect(
        _TARGET.database, _TARGET.migrator, passwords[_TARGET.migrator]
    ) as conn:
        if not apply_migration(conn, _TARGET):
            raise ValueError("FIXTURE_RESTORE_TARGET_NOT_FRESH")
        expected = inspect_restore_target(conn, _TARGET)
        restore(
            conn,
            _ORIGINAL,
            _TARGET,
            _ARCHIVE,
            receipt,
            expected_target=expected,
            confirmed=True,
        )
    with _connect("postgres", "lakekeeper", _admin_secret()) as admin:
        # 復元専用接続を閉じ、全ロールを再検証する。
        admin.execute(
            sql.SQL("ALTER ROLE {} NOLOGIN").format(
                sql.Identifier(_TARGET.migrator)
            )
        )
        activate_logins(
            admin, _TARGET, probe_connection=_connect, role_passwords=passwords
        )


def main() -> int:
    """秘密や実表データを出力しない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("backup", "restore"))
    args = parser.parse_args()
    if args.stage == "backup":
        backup_control()
    else:
        restore_control()
    print(f"GENERIC_CDC_CONTROL_BACKUP_PASS={args.stage}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print("GENERIC_CDC_CONTROL_BACKUP_FAILURE=" + type(error).__name__)
        raise SystemExit(1) from None
