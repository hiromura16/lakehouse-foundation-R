"""GitHub合成CDCだけに使う設定・資格情報を固定境界内で作る。"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import stat
from pathlib import Path

from hosted_stage import from_hosted

FIXTURE_DB = "cdc_generic_fixture"
ROLES = {
    "migrator": "foundation_r_cdc_control_migrator",
    "app": "foundation_r_cdc_control_app",
    "reader": "foundation_r_cdc_control_reader",
}
CONTROL_DB = "foundation_r_cdc_control"
SQL_READER = "generic_fixture_reader"
_INSERT_HEADER = "org.apache.kafka.connect.transforms.InsertHeader"


def _create(path: Path, content: str, mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)
        os.fchmod(stream.fileno(), mode)


def prepare() -> None:
    """実行ごとに新しい認証値と名前空間を用意する。"""
    stage = from_hosted(os.environ)
    root = stage.root
    metadata = root.stat(follow_symlinks=False)
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o700
        or metadata.st_uid != os.getuid()
    ):
        raise ValueError("合成用privateステージ以外には書き込みません")
    role_passwords = {role: secrets.token_hex(24) for role in ROLES}
    sa = "Aa9!" + secrets.token_hex(24)
    reader = "Bb8!" + secrets.token_hex(24)
    _create(root / "fixture-sql.env", f"MSSQL_SA_PASSWORD={sa}\n")
    # ホストでは0700の親ディレクトリに隔離。コンテナの専用UIDへbind。
    _create(
        root / "connector-sql.properties",
        f"user={SQL_READER}\npassword={reader}\n",
        0o444,
    )
    for role, password in role_passwords.items():
        _create(root / f"control-{role}.password", password + "\n")
    _create(
        root / "reader-setup.sql",
        f"""USE [master];
CREATE LOGIN [{SQL_READER}] WITH PASSWORD=N'{reader}';
GRANT VIEW SERVER STATE TO [{SQL_READER}];
GO
USE [{FIXTURE_DB}];
CREATE USER [{SQL_READER}] FOR LOGIN [{SQL_READER}];
GRANT VIEW DATABASE STATE TO [{SQL_READER}];
GRANT VIEW DEFINITION TO [{SQL_READER}];
GRANT SELECT ON SCHEMA::[fresh] TO [{SQL_READER}];
GRANT SELECT ON SCHEMA::[stage area] TO [{SQL_READER}];
GRANT SELECT ON SCHEMA::[cdc] TO [{SQL_READER}];
""",
    )
    _create(
        root / "cdc-settings.json",
        json.dumps(
            {
                "kafka": {
                    "bootstrap.servers": "generic-broker:9092",
                    "security.protocol": "PLAINTEXT",
                },
                "source": {
                    "topic_prefix": stage.topic_prefix,
                    "group_id": stage.topic_prefix + "-generic-consumer",
                    "iceberg_namespace": stage.namespace,
                    "poll_seconds": 1,
                    "batch_size": 16,
                },
                "control": {
                    "host": "catalog-db",
                    "port": 5432,
                    "database": CONTROL_DB,
                    "app_role": ROLES["app"],
                    "password_file": "/run/cdc/control-db-password",
                    "sslmode": "disable",
                },
            }
        )
        + "\n",
    )
    for role in ROLES:
        _create(
            root / f"restore-{role}.password", secrets.token_hex(24) + "\n"
        )
    updated = json.loads((root / "cdc-settings.json").read_text())
    updated["control"]["database"] = "foundation_r_cdc_control_restore_check"
    updated["control"]["app_role"] = "foundation_r_cdc_restore_app"
    _create(root / "restore-settings.json", json.dumps(updated) + "\n")
    updated["control"]["app_role"] = "foundation_r_cdc_restore_reader"
    _create(root / "restore-reader-settings.json", json.dumps(updated) + "\n")
    _create(
        root / "standalone.env",
        "GENERIC_CDC_CLUSTER_ID="
        + base64.urlsafe_b64encode(secrets.token_bytes(16))
        .rstrip(b"=")
        .decode()
        + "\n",
    )
    # 同じファイルを再作成せず、対象設定変更時にはコンテナ再作成する。
    fixture = (
        Path(__file__).resolve().with_name("generic-cdc-tables-initial.json")
    )
    _create(
        root / "generic-cdc-tables.json", fixture.read_text(encoding="utf-8")
    )


def connector_request(*, expanded: bool) -> str:
    """資格情報をファイルプロバイダー参照のまま組み立てる。"""
    stage = from_hosted(os.environ)
    file_name = (
        "generic-cdc-tables-expanded.json"
        if expanded
        else "generic-cdc-tables-initial.json"
    )
    data = json.loads(
        Path(__file__).resolve().with_name(file_name).read_text()
    )
    database = data["source"]["database"]
    selection = ",".join(
        re.escape(row["schema"] + "." + row["table"])
        for row in data["tables"]
        if row["enabled"]
    )
    props = "/run/generic-cdc-fixture/sql.properties"
    marking = {
        "header.converter": (
            "org.apache.kafka.connect.storage.SimpleHeaderConverter"
        )
    }
    names = []
    for number, row in enumerate(data["tables"]):
        if not row["enabled"]:
            continue
        label = f"capture{number}"
        names.append(label)
        topic = (
            f"{stage.topic_prefix}.{database}.{row['schema']}.{row['table']}"
        )
        topic = re.sub(r"[^A-Za-z0-9_.-]", "_", topic)
        marking.update(
            {
                f"transforms.{label}.type": _INSERT_HEADER,
                f"transforms.{label}.predicate": label,
                f"transforms.{label}.header": "x-foundation-cdc-generation",
                f"transforms.{label}.value.literal": row["capture_generation"],
                f"predicates.{label}.type": (
                    "org.apache.kafka.connect.transforms.predicates."
                    "TopicNameMatches"
                ),
                f"predicates.{label}.pattern": "^" + re.escape(topic) + "$",
            }
        )
    marking["transforms"] = ",".join(names)
    marking["predicates"] = ",".join(names)
    return json.dumps(
        {
            **marking,
            "connector.class": (
                "io.debezium.connector.sqlserver.SqlServerConnector"
            ),
            "database.hostname": "generic-sqlserver",
            "database.port": "1433",
            "database.names": FIXTURE_DB,
            "database.user": "${file:" + props + ":user}",
            "database.password": "${file:" + props + ":password}",
            "driver.encrypt": "true",
            "driver.trustServerCertificate": "true",
            "topic.prefix": stage.topic_prefix,
            "table.include.list": selection,
            "snapshot.mode": "initial",
            "snapshot.isolation.mode": "read_committed",
            "data.query.mode": "function",
            "include.schema.changes": "false",
            "decimal.handling.mode": "string",
            "event.processing.failure.handling.mode": "fail",
            "tombstones.on.delete": "true",
            "schema.history.internal.kafka.bootstrap.servers": (
                "generic-broker:9092"
            ),
            "schema.history.internal.kafka.topic": (
                stage.topic_prefix + "-schemas"
            ),
            "schema.history.internal.store.only.captured.tables.ddl": "false",
        },
        separators=(",", ":"),
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "apply", "expand"))
    args = parser.parse_args()
    if args.action == "prepare":
        prepare()
    else:
        print(connector_request(expanded=args.action == "expand"))
