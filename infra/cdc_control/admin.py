"""CDC専用の初期化・移行・アクセス規則計画。起動時には呼ばない。"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import sys
from pathlib import Path
from typing import Any

from infra.cdc_control.config import ControlNames, namespace_identifier
from infra.cdc_control.model import ControlError

SCHEMA = "cdc_control"
MIGRATION = Path(__file__).with_name("001_schema.sql")
_MIGRATION_LOCK = 203608260175210
_MARK = "foundation-r/cdc-control/v1"
_TABLE_PRIVILEGES = {
    "cdc_sources": "SELECT,INSERT,UPDATE",
    "cdc_partition_checkpoints": "SELECT,INSERT,UPDATE",
    "cdc_ingest_batches": "SELECT,INSERT,UPDATE",
    "cdc_source_blocks": "SELECT,INSERT,UPDATE",
    "cdc_failures": "SELECT,INSERT,UPDATE",
    "cdc_replay_runs": "SELECT,INSERT,UPDATE",
    "schema_migrations": "SELECT",
}


def quote(name: str) -> str:
    """限定済みのPostgreSQL識別子としてエスケープする。"""
    return '"' + namespace_identifier(name) + '"'


def render_hba(names: ControlNames) -> str:
    """既存HBAより前に置く、CDCロール専用の四つの規則を返す。"""
    users = ",".join(quote(role) for role in names.roles)
    db = quote(names.database)
    return (
        "# Foundation R CDC専用: 既存規則より前に置く。\n"
        f"local {db} {users} scram-sha-256\n"
        f"local all {users} reject\n"
        f"host {db} {users} all scram-sha-256\n"
        f"host all {users} all reject\n"
    )


def verify_hba(conn: Any, names: ControlNames) -> None:
    """現在のHBAファイル先頭の順序と既存規則の構文を検査する。"""
    rows = conn.execute(
        "SELECT type,database,user_name,address,auth_method,error "
        "FROM pg_catalog.pg_hba_file_rules ORDER BY rule_number NULLS LAST"
    ).fetchall()
    roles = list(names.roles)
    target = [names.database]
    expected = [
        ("local", target, roles, None, "scram-sha-256", None),
        ("local", ["all"], roles, None, "reject", None),
        ("host", target, roles, "all", "scram-sha-256", None),
        ("host", ["all"], roles, "all", "reject", None),
    ]
    if (
        len(rows) <= len(expected)
        or rows[: len(expected)] != expected
        or any(row[5] is not None for row in rows)
    ):
        raise ControlError("CONTROL_HBA_ISOLATION_UNVERIFIED")


def bootstrap(conn: Any, names: ControlNames) -> None:
    """管理者の明示操作で専用DB・無資格のロールだけ作成する。"""
    if not conn.autocommit:
        raise ControlError("CONTROL_BOOTSTRAP_AUTOCOMMIT_REQUIRED")
    verify_hba(conn, names)
    with conn.transaction():
        conn.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,)
        )
        for role in names.roles:
            record = conn.execute(
                "SELECT oid,rolsuper,rolinherit,rolcreaterole,rolcreatedb,"
                "rolreplication,rolbypassrls,"
                "pg_catalog.shobj_description(oid,'pg_authid') "
                "FROM pg_catalog.pg_roles WHERE rolname=%s",
                (role,),
            ).fetchone()
            if record is None:
                ident = quote(role)
                conn.execute(
                    f"CREATE ROLE {ident} NOLOGIN NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
                )
                conn.execute(f"COMMENT ON ROLE {ident} IS '{_MARK}'")
            else:
                if record[7] != _MARK or any(record[1:7]):
                    raise ControlError("CONTROL_BOOTSTRAP_ROLE_COLLISION")
                if conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members "
                    "WHERE member=%s OR roleid=%s)",
                    (record[0], record[0]),
                ).fetchone() != (False,):
                    raise ControlError("CONTROL_BOOTSTRAP_ROLE_MEMBERSHIP")
    db = quote(names.database)
    owner = quote(names.migrator)
    # CREATE DATABASEはトランザクションの外でのみ実行可能。
    # 所有・由来が未確認な同名DBを取り込まない。
    locked = conn.execute(
        "SELECT pg_catalog.pg_try_advisory_lock(%s::bigint)",
        (_MIGRATION_LOCK,),
    ).fetchone()
    if locked != (True,):
        raise ControlError("CONTROL_BOOTSTRAP_BUSY")
    try:
        record = conn.execute(
            "SELECT pg_catalog.pg_get_userbyid(datdba),"
            "pg_catalog.shobj_description(oid,'pg_database') "
            "FROM pg_catalog.pg_database WHERE datname=%s",
            (names.database,),
        ).fetchone()
        if record is None:
            conn.execute(
                f"CREATE DATABASE {db} WITH OWNER {owner} TEMPLATE template0"
            )
        elif record != (names.migrator, _MARK):
            raise ControlError("CONTROL_BOOTSTRAP_DATABASE_COLLISION")
        with conn.transaction():
            conn.execute(f"REVOKE ALL ON DATABASE {db} FROM PUBLIC")
            conn.execute(
                f"GRANT CONNECT ON DATABASE {db} TO {quote(names.app)}, "
                f"{quote(names.reader)}"
            )
            conn.execute(f"COMMENT ON DATABASE {db} IS '{_MARK}'")
    finally:
        conn.execute(
            "SELECT pg_catalog.pg_advisory_unlock(%s::bigint)",
            (_MIGRATION_LOCK,),
        )


def activate_logins(conn: Any, names: ControlNames) -> None:
    """SCRAMの準備済みロールだけ、明示操作で接続可能にする。"""
    verify_hba(conn, names)
    with conn.transaction():
        for role in names.roles:
            row = conn.execute(
                "SELECT pg_catalog.shobj_description(oid,'pg_authid'),"
                "starts_with(rolpassword,'SCRAM-SHA-256$'),"
                "rolsuper,rolcreaterole,"
                "rolcreatedb,rolreplication,rolbypassrls,rolinherit,"
                "NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members "
                "WHERE member=r.oid OR roleid=r.oid) "
                "FROM pg_catalog.pg_authid AS r WHERE rolname=%s",
                (role,),
            ).fetchone()
            if row != (
                _MARK,
                True,
                False,
                False,
                False,
                False,
                False,
                False,
                True,
            ):
                raise ControlError("CONTROL_LOGIN_ROLE_NOT_READY")
            conn.execute(f"ALTER ROLE {quote(role)} LOGIN")


def apply_migration(conn: Any, names: ControlNames) -> bool:
    """移行専用ロールで、チェックサム付きSQLを一度だけ適用する。"""
    code = MIGRATION.read_bytes()
    digest = hashlib.sha256(code).hexdigest()
    with conn.transaction():
        if conn.execute(
            "SELECT current_database(),current_user"
        ).fetchone() != (names.database, names.migrator):
            raise ControlError("CONTROL_MIGRATION_WRONG_TARGET")
        conn.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,)
        )
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("CREATE SCHEMA IF NOT EXISTS cdc_control")
        if conn.execute(
            "SELECT pg_catalog.pg_get_userbyid(nspowner) "
            "FROM pg_catalog.pg_namespace WHERE nspname='cdc_control'"
        ).fetchone() != (names.migrator,):
            raise ControlError("CONTROL_MIGRATION_SCHEMA_OWNER")
        conn.execute("REVOKE ALL ON SCHEMA cdc_control FROM PUBLIC")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cdc_control.schema_migrations ("
            "version integer PRIMARY KEY, checksum text NOT NULL "
            "CHECK (checksum ~ '^[0-9a-f]{64}$'), "
            "applied_at timestamptz NOT NULL DEFAULT statement_timestamp())"
        )
        existing = conn.execute(
            "SELECT version,checksum FROM cdc_control.schema_migrations "
            "ORDER BY version"
        ).fetchall()
        if existing and existing != [(1, digest)]:
            raise ControlError("CONTROL_MIGRATION_HISTORY_MISMATCH")
        if not existing:
            conn.execute(code.decode("utf-8"))
            conn.execute(
                "INSERT INTO cdc_control.schema_migrations (version,checksum) "
                "VALUES (1,%s)",
                (digest,),
            )
        app, reader = quote(names.app), quote(names.reader)
        conn.execute(f"REVOKE ALL ON SCHEMA cdc_control FROM {app}, {reader}")
        conn.execute(f"GRANT USAGE ON SCHEMA cdc_control TO {app}, {reader}")
        for table, permissions in _TABLE_PRIVILEGES.items():
            target = f"{SCHEMA}.{table}"
            conn.execute(
                f"REVOKE ALL ON TABLE {target} FROM PUBLIC, {app}, {reader}"
            )
            conn.execute(f"GRANT {permissions} ON TABLE {target} TO {app}")
            conn.execute(f"GRANT SELECT ON TABLE {target} TO {reader}")
        sequence = "cdc_control.cdc_failures_failure_id_seq"
        conn.execute(
            f"REVOKE ALL ON SEQUENCE {sequence} FROM PUBLIC,{app},{reader}"
        )
        conn.execute(f"GRANT USAGE ON SEQUENCE {sequence} TO {app}")
        conn.execute(f"GRANT SELECT ON SEQUENCE {sequence} TO {reader}")
        return not existing


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("render-hba", "bootstrap", "activate-logins", "migrate"),
    )
    defaults = ControlNames()
    for name in ("database", "migrator", "app", "reader"):
        parser.add_argument("--" + name, default=getattr(defaults, name))
    parser.add_argument("--host", default="catalog-db")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--maintenance-database", default="postgres")
    parser.add_argument("--maintenance-role")
    parser.add_argument("--sslmode", choices=("disable", "verify-full"))
    parser.add_argument("--sslrootcert")
    return parser


def main() -> int:
    """管理操作を明示選択し、生のドライバエラーは出さない。"""
    args = _parser().parse_args()
    try:
        names = ControlNames(
            args.database, args.migrator, args.app, args.reader
        )
        if args.action == "render-hba":
            print(render_hba(names), end="")
            return 0
        if (
            args.sslmode not in ("disable", "verify-full")
            or (
                args.sslmode == "disable"
                and (args.host != "catalog-db" or args.sslrootcert)
            )
            or (args.sslmode == "verify-full" and not args.sslrootcert)
        ):
            raise ControlError("CONTROL_ADMIN_SSL_MODE_REQUIRED")
        privileged = args.action in ("bootstrap", "activate-logins")
        if privileged and (
            not args.maintenance_role
            or args.maintenance_role in names.roles
            or args.maintenance_database == names.database
        ):
            raise ControlError("CONTROL_BOOTSTRAP_ADMIN_REQUIRED")
        if not sys.stdin.isatty():
            raise ControlError("CONTROL_ADMIN_TERMINAL_REQUIRED")
        import psycopg

        params = {
            "host": args.host,
            "port": args.port,
            "sslmode": args.sslmode,
            "connect_timeout": 5,
            "dbname": (
                args.maintenance_database if privileged else names.database
            ),
            "user": (args.maintenance_role if privileged else names.migrator),
            "password": getpass.getpass("PostgreSQLパスワード: "),
            "autocommit": privileged,
        }
        if args.sslrootcert:
            params["sslrootcert"] = args.sslrootcert
        with psycopg.connect(**params) as conn:
            if args.action == "bootstrap":
                bootstrap(conn, names)
            elif args.action == "activate-logins":
                activate_logins(conn, names)
            else:
                apply_migration(conn, names)
        print("CDC制御DBの処理が完了しました。")
        return 0
    except ControlError as exc:
        print(exc.code)
        return 1
    except Exception:
        print("CONTROL_ADMIN_FAILED")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
