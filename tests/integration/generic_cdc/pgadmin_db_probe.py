"""診断専用IPから、実PostgreSQLのreader境界を確認する。"""

from __future__ import annotations

import ipaddress
import sys
from pathlib import Path

import psycopg

_STAGE = Path("/run/generic-cdc-bootstrap")
_DB = "foundation_r_cdc_control"
_READER = "foundation_r_cdc_control_reader"
_APP = "foundation_r_cdc_control_app"

_WRITE_PROBES = (
    (
        "INSERT",
        "INSERT INTO cdc_control.cdc_sources (source_id) "
        "SELECT source_id FROM cdc_control.cdc_sources WHERE false",
    ),
    (
        "UPDATE",
        "UPDATE cdc_control.cdc_sources SET source_id=source_id WHERE false",
    ),
    ("DELETE", "DELETE FROM cdc_control.cdc_sources WHERE false"),
    ("DDL", "CREATE TABLE cdc_control.ui_write_probe (value integer)"),
)


def verify_reader_denials(conn) -> None:
    """実DBの権限拒否だけを合格とし、誤って許可されても必ずrollbackする。"""
    for operation, statement in _WRITE_PROBES:
        try:
            with conn.transaction(force_rollback=True):
                conn.execute(statement)
        except psycopg.Error as exc:
            if exc.sqlstate != "42501":
                raise ValueError("FIXTURE_READER_DENIAL_UNPROVEN") from None
        else:
            raise ValueError("FIXTURE_READER_MUTATION_ACCEPTED_" + operation)
        print("GENERIC_CDC_PGADMIN_POSTGRES_DENIED=" + operation)


def connection(database: str, user: str, password: str):
    """公開・一般接続先ではなく診断専用aliasへ接続する。"""
    return psycopg.connect(
        host="catalog-db-control-admin",
        dbname=database,
        user=user,
        password=password,
        sslmode="disable",
        autocommit=True,
        connect_timeout=5,
    )


def reject(database: str, user: str, password: str) -> None:
    """認証経路が有効な場合の明示的な拒否だけを合格にする。"""
    try:
        with connection(database, user, password):
            pass
    except psycopg.OperationalError as exc:
        if exc.sqlstate not in {"28000", "42501"} and "pg_hba.conf" not in str(
            exc
        ):
            raise ValueError("FIXTURE_PGADMIN_REJECTION_UNPROVEN") from None
    else:
        raise ValueError("FIXTURE_PGADMIN_UNEXPECTED_CONNECTION")


def main(subnet: str) -> None:
    """実readerからSELECTし、同じネットワークの役割混在を拒む。"""
    reader = (_STAGE / "control-reader.password").read_text().strip()
    app = (_STAGE / "control-app.password").read_text().strip()
    admin = dict(
        line.split("=", 1)
        for line in (_STAGE / "site.env").read_text().splitlines()
        if "=" in line
    )["CATALOG_DB_PASSWORD"]
    network = ipaddress.ip_network(subnet)
    with connection(_DB, _READER, reader) as conn:
        ip, who, db, total = conn.execute(
            "SELECT inet_client_addr()::text, current_user, "
            "current_database(), "
            "count(*) FROM cdc_control.cdc_sources"
        ).fetchone()
        address = ipaddress.ip_address(ip.split("/")[0])
        if who != _READER or db != _DB or address not in network or total < 1:
            raise ValueError("FIXTURE_PGADMIN_READER_SELECT_UNVERIFIED")
        print("GENERIC_CDC_PGADMIN_POSTGRES_READER_SELECT_PASS")
        verify_reader_denials(conn)
    reject("lakekeeper", _READER, reader)
    print("GENERIC_CDC_PGADMIN_POSTGRES_LAKEKEEPER_DENIED")
    reject(_DB, _APP, app)
    reject("lakekeeper", "lakekeeper", admin)
    print("GENERIC_CDC_PGADMIN_NETWORK_ROLES_PASS")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as error:
        safe = {
            "FIXTURE_READER_MUTATION_ACCEPTED_" + code
            for code, _ in _WRITE_PROBES
        } | {
            "FIXTURE_READER_DENIAL_UNPROVEN",
            "FIXTURE_PGADMIN_READER_SELECT_UNVERIFIED",
        }
        code = str(error) if type(error) is ValueError else ""
        print(
            "FIXTURE_PGADMIN_DB_FAILURE="
            + (code if code in safe else type(error).__name__)
        )
        raise SystemExit(1) from None
