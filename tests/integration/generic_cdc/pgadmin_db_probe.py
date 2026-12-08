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
        ip, who = conn.execute(
            "SELECT inet_client_addr()::text, current_user"
        ).fetchone()
        address = ipaddress.ip_address(ip.split("/")[0])
        if who != _READER or address not in network:
            raise ValueError("FIXTURE_PGADMIN_WRONG_NETWORK")
        conn.execute("SELECT count(*) FROM cdc_control.cdc_sources")
    reject("lakekeeper", _READER, reader)
    reject(_DB, _APP, app)
    reject("lakekeeper", "lakekeeper", admin)
    print("GENERIC_CDC_PGADMIN_NETWORK_ROLES_PASS")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as error:
        print("FIXTURE_PGADMIN_DB_FAILURE=" + type(error).__name__)
        raise SystemExit(1) from None
