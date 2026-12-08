"""設定で選択したSQL Server表を、汎用CDC基盤で処理する入口。"""

import json
import logging
import os
import re
import sys
from pathlib import Path

from scripts.cdc_table_config import load_table_config, read_config_bytes
from scripts.cdc_topic_layout import data_topic_name, topic_layout

SETTINGS = Path("/run/cdc/settings.json")
TABLES = Path("/run/cdc/cdc-tables.json")
REPLAY = Path("/run/cdc/replay.json")
KAFKA_KEYS = {
    "bootstrap.servers",
    "security.protocol",
    "sasl.mechanism",
    "sasl.username",
    "sasl.password",
    "ssl.ca.location",
}


def kafka_settings(value):
    """配送保証を上書きする設定を拒み、接続に必要な項目だけ返す。"""
    if (
        not isinstance(value, dict)
        or not value.keys() <= KAFKA_KEYS
        or not all(isinstance(val, str) and val for val in value.values())
        or not value.get("bootstrap.servers")
    ):
        raise ValueError("CDC_KAFKA_SETTINGS_INVALID")
    protocol = value.get("security.protocol")
    if protocol not in {"SSL", "SASL_SSL", "PLAINTEXT"}:
        raise ValueError("CDC_KAFKA_PROTOCOL_REQUIRED")
    if (
        protocol == "PLAINTEXT"
        and os.environ.get("CDC_ALLOW_PLAINTEXT") != "1"
    ):
        raise ValueError("CDC_PLAINTEXT_REQUIRES_ISOLATED_TEST")
    tls_ca = value.get("ssl.ca.location")
    if tls_ca not in (None, "/run/cdc/broker-ca.pem"):
        raise ValueError("CDC_KAFKA_CA_PATH_INVALID")
    sasl = {"sasl.mechanism", "sasl.username", "sasl.password"}
    present = sasl.intersection(value)
    if (protocol == "SASL_SSL" and present != sasl) or (
        protocol != "SASL_SSL" and present
    ):
        raise ValueError("CDC_KAFKA_SASL_SETTINGS_INVALID")
    return value


def settings(path):
    """別々の入力で配送位置や業務表を二重に選択させない。"""
    data = read_config_bytes(
        path,
        max_bytes=64 * 1024,
        error_factory=ValueError,
        code_prefix="CDC_SETTINGS",
        owner_only=True,
    )
    doc = json.loads(data, object_pairs_hook=unique_settings)
    if not isinstance(doc, dict) or doc.keys() != {
        "kafka",
        "source",
        "control",
    }:
        raise ValueError("CDC_RUNTIME_SETTINGS_INVALID")
    source = doc["source"]
    if not isinstance(source, dict) or source.keys() != {
        "topic_prefix",
        "group_id",
        "iceberg_namespace",
        "poll_seconds",
        "batch_size",
    }:
        raise ValueError("CDC_RUNTIME_SOURCE_INVALID")
    prefix = source["topic_prefix"]
    if (
        not isinstance(prefix, str)
        or not re.fullmatch(
            r"foundation-r-cdc-[a-z0-9][a-z0-9-]{0,49}", prefix
        )
        or prefix in {"foundation-r-cdc-stage3", "foundation-r-cdc-poc"}
        or source["group_id"] != f"{prefix}-generic-consumer"
        or not isinstance(source["iceberg_namespace"], str)
        or not re.fullmatch(
            r"[a-z][a-z0-9_]{0,43}", source["iceberg_namespace"]
        )
        or type(source["poll_seconds"]) is not int
        or not 1 <= source["poll_seconds"] <= 30
        or type(source["batch_size"]) is not int
        or not 1 <= source["batch_size"] <= 1000
    ):
        raise ValueError("CDC_RUNTIME_ISOLATION_REQUIRED")
    control = doc["control"]
    # pgAdmin、DBA、および他機能の秘密はConsumerへ参照させない。
    if (
        not isinstance(control, dict)
        or control.get("host") != "catalog-db"
        or control.get("port") != 5432
        or control.get("password_file") != "/run/cdc/control-db-password"
    ):
        raise ValueError("CDC_CONTROL_MOUNT_REQUIRED")
    return source, kafka_settings(doc["kafka"]), control


def unique_settings(pairs):
    """同じキーの後勝ちによる設定の差し替えを拒否する。"""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("CDC_RUNTIME_DUPLICATE_SETTING")
        result[key] = value
    return result


def sources_from_config(config, prefix):
    """テーブル設定からKafkaと業務ソースの契約を一つだけ組み立てる。"""
    from infra.cdc.generic_contract import Source

    layout = topic_layout(
        prefix=prefix,
        database=config.database,
        enabled_tables=config.enabled_tables,
        infrastructure=(
            f"{prefix}-connect-config",
            f"{prefix}-connect-offset",
            f"{prefix}-connect-status",
            f"{prefix}-schema-history",
        ),
    )
    by_topic = {
        data_topic_name(prefix, config.database, row.qualified_name): row
        for row in config.enabled_selections
    }
    return tuple(
        Source(
            logical_server=prefix,
            database=config.database,
            schema=by_topic[name].schema,
            table=by_topic[name].table,
            primary_key=by_topic[name].primary_key,
            current_state=by_topic[name].current_state,
            capture_generation=by_topic[name].capture_generation,
            topic=name,
        )
        for name in layout.data
    )


def open_catalog():
    """既存カタログ設定を、静的設定検査と分離して読み込む。"""
    from native import storage

    return storage.catalog()


def run_replay(sources, control, namespace):
    """明示した原本範囲だけを隔離して再構築する。"""
    from infra.cdc.generic_replay import ReplayRequest, replay_history

    data = read_config_bytes(
        REPLAY,
        max_bytes=16 * 1024,
        error_factory=ValueError,
        code_prefix="CDC_REPLAY",
        owner_only=True,
    )
    doc = json.loads(data, object_pairs_hook=unique_settings)
    if not isinstance(doc, dict):
        raise ValueError("CDC_REPLAY_REQUEST_INVALID")
    request = ReplayRequest(**doc)
    chosen = tuple(s for s in sources if s.source_id == request.source_id)
    if len(chosen) != 1:
        raise ValueError("CDC_REPLAY_SOURCE_NOT_SELECTED")
    receipt = replay_history(
        source=chosen[0],
        request=request,
        control=control,
        catalog=open_catalog(),
        live_namespace=namespace,
    )
    # LSN・Kafka識別子・中間例外・業務内容は実行ログへ出さない。
    print(
        json.dumps(
            {
                "event": "cdc.replay_complete",
                "bronze_count": receipt.bronze_count,
                "quarantine_count": receipt.quarantine_count,
            }
        ),
        flush=True,
    )


def main(command="consume"):
    """合成・本運用とも同じ入口で、許可した資源だけを起動する。"""
    from infra.cdc_control.config import ControlSettings
    from infra.cdc_control.store import PostgresControlStore

    logging.disable(logging.CRITICAL)
    source, kafka, control = settings(SETTINGS)
    control_settings = ControlSettings.from_mapping(control)
    control_store = PostgresControlStore(connect=control_settings.connect)
    sources = sources_from_config(
        load_table_config(TABLES), source["topic_prefix"]
    )
    namespace = source["iceberg_namespace"]
    if command == "replay":
        run_replay(sources, control_store, namespace)
        return
    if command != "consume":
        raise ValueError("CDC_COMMAND_INVALID")

    from infra.cdc.generic_runtime import run

    run(
        sources=sources,
        kafka_settings=kafka,
        group_id=source["group_id"],
        poll_seconds=source["poll_seconds"],
        batch_size=source["batch_size"],
        catalog=open_catalog(),
        control=control_store,
        namespace=namespace,
    )


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        if args not in ([], ["replay"]):
            raise ValueError("CDC_COMMAND_INVALID")
        main(args[0] if args else "consume")
    except Exception as error:
        # 例外の本文・設定値・原本本文をプロセス出力へ流さない。
        print(
            json.dumps(
                {
                    "event": "cdc.runtime_stopped",
                    "error_type": type(error).__name__,
                }
            ),
            flush=True,
        )
        raise SystemExit(1) from None
