"""合成E2Eの1回限りのPostgreSQL初期化と権限検査。"""

from __future__ import annotations

import argparse
from pathlib import Path

import psycopg
from psycopg import sql

from infra.cdc_control.admin import activate_logins, apply_migration, bootstrap
from infra.cdc_control.config import ControlNames

FIXTURE = Path("/run/generic-cdc-bootstrap")


def _connect(role: str, database: str, password: str):
    return psycopg.connect(
        host="catalog-db",
        dbname=database,
        user=role,
        password=password,
        connect_timeout=5,
        sslmode="disable",
        autocommit=True,
    )


def _password(role: str) -> str:
    if role == "superuser":
        values = dict(
            line.split("=", 1)
            for line in (FIXTURE / "site.env").read_text().splitlines()
            if "=" in line
        )
        return values["CATALOG_DB_PASSWORD"]
    return (FIXTURE / f"control-{role}.password").read_text().strip()


def prepare() -> None:
    """専用DBと3ロールを、既存の初期化APIから作る。"""
    names = ControlNames()
    with _connect("lakekeeper", "postgres", _password("superuser")) as admin:
        bootstrap(admin, names)
        for role_kind in ("migrator", "app", "reader"):
            role = getattr(names, role_kind)
            admin.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role),
                    sql.Literal(_password(role_kind)),
                )
            )
        activate_logins(
            admin,
            names,
            probe_connection=lambda database, role, password: _connect(
                role, database, password
            ),
            role_passwords={
                getattr(names, kind): _password(kind)
                for kind in ("migrator", "app", "reader")
            },
        )
    with _connect(names.migrator, names.database, _password("migrator")) as c:
        if not apply_migration(c, names) or apply_migration(c, names):
            raise ValueError("CDC_FIXTURE_MIGRATION_NOT_IDEMPOTENT")


def verify_roles() -> None:
    """明示的な実接続で権限とLakekeeperの分離を検査する。"""
    names = ControlNames()
    with _connect("lakekeeper", "lakekeeper", _password("superuser")) as c:
        rows = c.execute("SELECT current_database()").fetchone()
        if rows != ("lakekeeper",):
            raise ValueError("CDC_FIXTURE_CATALOG_CONNECTION_CHANGED")
    for role_kind in ("app", "reader"):
        role = getattr(names, role_kind)
        credential = _password(role_kind)
        with _connect(role, names.database, credential) as c:
            if c.execute("SELECT current_user").fetchone() != (role,):
                raise ValueError("CDC_FIXTURE_ROLE_MISMATCH")
            try:
                c.execute(
                    "CREATE TABLE cdc_control.rejected_ddl_probe (x integer)"
                )
            except psycopg.errors.InsufficientPrivilege:
                pass
            else:
                raise ValueError("CDC_FIXTURE_DDL_UNEXPECTEDLY_ALLOWED")
            if role_kind == "reader":
                c.execute("SELECT count(*) FROM cdc_control.cdc_sources")
                try:
                    c.execute(
                        "UPDATE cdc_control.cdc_sources "
                        "SET source_id=source_id WHERE false"
                    )
                except psycopg.errors.InsufficientPrivilege:
                    pass
                else:
                    raise ValueError("CDC_FIXTURE_WRITE_UNEXPECTEDLY_ALLOWED")
        try:
            with _connect(role, "lakekeeper", credential):
                pass
        except psycopg.OperationalError as exc:
            if exc.sqlstate not in {
                "28000",
                "42501",
            } and "pg_hba.conf" not in str(exc):
                raise
        else:
            raise ValueError("CDC_FIXTURE_CATALOG_CROSS_CONNECT_ALLOWED")


def main() -> int:
    """合成実行の固定コードだけを出力する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("bootstrap", "roles"))
    args = parser.parse_args()
    if args.stage == "bootstrap":
        prepare()
    else:
        verify_roles()
    print(f"GENERIC_CDC_CONTROL_PASS={args.stage}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, psycopg.Error) as error:
        # 値を表示せず、エラーの分類だけを返す。
        print("GENERIC_CDC_CONTROL_FAILURE=" + type(error).__name__)
        raise SystemExit(1) from None
