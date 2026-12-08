"""製品のControl DB論理保存・復元を使い捨てPGで実行する。"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
from dataclasses import asdict
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen
from os import open as open_file
from pathlib import Path

from infra.cdc_control.admin import activate_logins, apply_migration, bootstrap
from infra.cdc_control.backup import (
    BackupReceipt,
    RestoreTarget,
    backup,
    inspect_restore_target,
    restore,
)
from infra.cdc_control.config import ControlNames

_STAGE = Path("/run/generic-cdc-bootstrap")
_ARCHIVE = _STAGE / "control-backup.bin"
_RECEIPT = _STAGE / "control-receipt.json"
_TARGET_RECEIPT = _STAGE / "control-restore-target.json"
_APPROVED_PROOF = _STAGE / "restore-completed.json"
_ARCHIVE_AUTHORIZATION = _STAGE / "control-authorized-archive.sha256"
_ORIGINAL = ControlNames()
_TARGET = ControlNames(
    database="foundation_r_cdc_control_restore_check",
    migrator="foundation_r_cdc_restore_migrator",
    app="foundation_r_cdc_restore_app",
    reader="foundation_r_cdc_restore_reader",
)


def _connect(database: str, role: str, password: str):
    import psycopg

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


def is_capacity_refusal(error: Exception) -> bool:
    """接続開始時にSQLSTATEが消える場合、固定のPG拒否行だけを認める。"""
    sqlstate = getattr(error, "sqlstate", None)
    if sqlstate is not None:
        return sqlstate == "53300"
    # libpqはhostaddr、またはホスト名と解決済みアドレスを表示する。
    # factory・先行接続・DB識別・LIMIT=1の確認を置換しない。
    text = str(error).removesuffix("\n")
    if len(text) > 512 or "\n" in text or "\r" in text:
        return False
    found = re.fullmatch(
        r'(?:connection failed: )?connection to server at "([^"]+)"'
        r"(?: \(([^()]+)\))?, port 5432 failed: FATAL:[ \t]+"
        r'too many connections for database "'
        + re.escape(_TARGET.database)
        + r'"',
        text,
        flags=re.ASCII,
    )
    if found is None:
        return False
    host, resolved = found.groups()
    if resolved is not None and host != "catalog-db":
        return False
    if host == "catalog-db" and resolved is None:
        return True
    try:
        ipaddress.ip_address(resolved or host)
    except ValueError:
        return False
    return True


def prove_session_capacity(app_password: str, expected: int) -> None:
    """排他ロックを保持したConsumerと同じく、同時に2接続を使う。"""
    import psycopg

    with _connect(_TARGET.database, _TARGET.app, app_password) as first:
        first_pid = first.execute("SELECT pg_backend_pid()").fetchone()[0]
        try:
            with _connect(
                _TARGET.database, _TARGET.app, app_password
            ) as second:
                second_pid = second.execute(
                    "SELECT pg_backend_pid()"
                ).fetchone()[0]
        except psycopg.Error as error:
            if expected == 1 and is_capacity_refusal(error):
                return
            raise ValueError(
                "FIXTURE_RESTORE_SECOND_CONNECTION_FAILED"
            ) from None
        if expected != 2 or first_pid == second_pid:
            raise ValueError("FIXTURE_RESTORE_SESSION_BOUNDARY_UNVERIFIED")


def prepare_disposable_reconciliation(
    admin, target, receipt, app_password: str
) -> None:
    """合成の復元先だけを、復元完了後に短時間の照合へ引き渡す。"""
    from psycopg import sql

    matrix = admin.execute(
        "SELECT d.oid::bigint,pg_catalog.pg_get_userbyid(d.datdba),"
        "d.datconnlimit, c.system_identifier::text,"
        "(current_setting('server_version_num')::integer / 10000), "
        "NOT EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity "
        "WHERE datid=d.oid) "
        "FROM pg_catalog.pg_database AS d "
        "CROSS JOIN pg_catalog.pg_control_system() AS c "
        "WHERE d.datname=%s",
        (_TARGET.database,),
    ).fetchone()
    if (
        target.database != _TARGET.database
        or target.database_oid == receipt.database_oid
        or target.cluster_id != receipt.cluster_id
        or target.role != _TARGET.migrator
        or target.host != "catalog-db"
        or target.port != 5432
        or matrix
        != (
            target.database_oid,
            _TARGET.migrator,
            1,
            target.cluster_id,
            target.pg_major,
            True,
        )
    ):
        raise ValueError("FIXTURE_RESTORE_HANDOFF_WRONG_TARGET")
    prove_session_capacity(app_password, 1)
    admin.execute(
        sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 2").format(
            sql.Identifier(_TARGET.database)
        )
    )
    actual = admin.execute(
        "SELECT datconnlimit FROM pg_catalog.pg_database "
        "WHERE datname=%s AND oid::bigint=%s",
        (_TARGET.database, target.database_oid),
    ).fetchone()
    if actual != (2,):
        raise ValueError("FIXTURE_RESTORE_TWO_SESSIONS_NOT_PINNED")
    prove_session_capacity(app_password, 2)
    print("GENERIC_CDC_RESTORE_SESSION_HANDOFF_PASS")


def original_receipt() -> BackupReceipt:
    fields = json.loads(_RECEIPT.read_text(encoding="utf-8"))
    fields["migration"] = tuple(fields["migration"])
    return BackupReceipt(**fields)


def restore_passwords() -> dict[str, str]:
    return {
        getattr(_TARGET, role): _secret("restore-" + role)
        for role in ("app", "migrator", "reader")
    }


def assert_restore_roles(admin, *, reader_enabled: bool) -> None:
    """復元先の3ロールを別の管理セッションから確認する。"""
    roles = dict(
        admin.execute(
            "SELECT rolname,rolcanlogin FROM pg_catalog.pg_roles "
            "WHERE rolname=ANY(%s)",
            (list(_TARGET.roles),),
        ).fetchall()
    )
    if roles != {
        role: reader_enabled and role == _TARGET.reader
        for role in _TARGET.roles
    }:
        raise ValueError("FIXTURE_RESTORE_READER_MODE_UNVERIFIED")


def refuse_wrong_archive(receipt, expected, approved: str) -> None:
    """形式が正しいが一致しない承認値は、同じ合成原本で拒否する。"""
    from infra.cdc_control.reconcile import approved_restore

    from infra.cdc_control.model import ControlError

    if re.fullmatch(r"[0-9a-f]{64}", approved) is None:
        raise ValueError("FIXTURE_RESTORE_SHA_FORMAT_INVALID")
    replacement = "0" if approved[0] != "0" else "1"
    wrong = replacement + approved[1:]
    try:
        approved_restore(_TARGET, _ARCHIVE, receipt, expected, wrong)
    except ControlError as error:
        if error.code == "CONTROL_RESTORE_PROOF_UNVERIFIED":
            return
    raise ValueError("FIXTURE_RESTORE_FALSE_SHA_ACCEPTED")


def restore_control() -> None:
    """別の空DBへ復元し、単一sessionのreaderだけを有効化する。"""
    from infra.cdc_control.reconcile import approved_restore
    from psycopg import sql

    from infra.cdc_control.backup_cli import _write

    receipt = original_receipt()
    passwords = restore_passwords()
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
    approved = _ARCHIVE_AUTHORIZATION.read_text(encoding="ascii").strip()
    with _connect("postgres", "lakekeeper", _admin_secret()) as admin:
        # 旧migrator接続を閉じてNOLOGINへ戻してから、readerだけを許可する。
        admin.execute(
            sql.SQL("ALTER ROLE {} NOLOGIN").format(
                sql.Identifier(_TARGET.migrator)
            )
        )
        assert_restore_roles(admin, reader_enabled=False)
        refuse_wrong_archive(receipt, expected, approved)
        assert_restore_roles(admin, reader_enabled=False)
        if _APPROVED_PROOF.exists():
            raise ValueError("FIXTURE_RESTORE_UNAPPROVED_PROOF_WRITTEN")
        print("GENERIC_CDC_RESTORE_WRONG_SHA_REJECT_PASS")
        proof = approved_restore(
            _TARGET, _ARCHIVE, receipt, expected, approved
        )
        activate_logins(
            admin,
            _TARGET,
            probe_connection=_connect,
            role_passwords={_TARGET.reader: passwords[_TARGET.reader]},
            restored_target_connection=lambda: _connect(
                _TARGET.database, "lakekeeper", _admin_secret()
            ),
            restore_proof=proof,
            write_restore_proof=lambda approved: _write(
                _APPROVED_PROOF, approved
            ),
        )
        assert_restore_roles(admin, reader_enabled=True)
    fd = open_file(_TARGET_RECEIPT, O_WRONLY | O_CREAT | O_EXCL, 0o600)
    with fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(asdict(expected), stream)


def native_fixture_handoff() -> None:
    """読取検査とは別に、旧来の再起動ブロックの合成専用境界を準備する。"""
    from psycopg import sql

    expected = RestoreTarget(**json.loads(_TARGET_RECEIPT.read_text()))
    passwords = restore_passwords()
    with _connect("postgres", "lakekeeper", _admin_secret()) as admin:
        assert_restore_roles(admin, reader_enabled=True)
        admin.execute(
            sql.SQL("ALTER ROLE {} NOLOGIN").format(
                sql.Identifier(_TARGET.reader)
            )
        )
        activate_logins(
            admin, _TARGET, probe_connection=_connect, role_passwords=passwords
        )
        prepare_disposable_reconciliation(
            admin, expected, original_receipt(), passwords[_TARGET.app]
        )


def main() -> int:
    """秘密や実表データを出力しない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("backup", "restore", "handoff"))
    parser.add_argument("--fixture-prefix", required=True)
    args = parser.parse_args()
    from native import cdc

    source, kafka, _ = cdc.settings(cdc.SETTINGS)
    if (
        re.fullmatch(
            r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", args.fixture_prefix
        )
        is None
        or source["topic_prefix"] != args.fixture_prefix
        or kafka["bootstrap.servers"] != "generic-broker:9092"
    ):
        raise ValueError("FIXTURE_RESTORE_SCOPE_INVALID")
    if args.stage == "backup":
        backup_control()
    elif args.stage == "restore":
        restore_control()
    else:
        native_fixture_handoff()
    print(f"GENERIC_CDC_CONTROL_BACKUP_PASS={args.stage}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print("GENERIC_CDC_CONTROL_BACKUP_FAILURE=" + type(error).__name__)
        raise SystemExit(1) from None
