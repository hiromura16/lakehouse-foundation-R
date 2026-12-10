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
TABLES = Path("/run/cdc/generic-cdc-tables.json")
REPLAY = Path("/run/cdc/replay.json")
RESTORE_PROOF = Path("/run/cdc/restore-completed.json")
KAFKA_KEYS = {
    "bootstrap.servers",
    "security.protocol",
    "sasl.mechanism",
    "sasl.username",
    "sasl.password",
    "ssl.ca.location",
}


# 起動入口で許可した固定コードだけを出す。外部例外の本文は通さない。
PUBLIC_CODES = frozenset(
    {
        "BATCH_BRONZE_RECEIPT_UNVERIFIED",
        "BATCH_CHECKPOINT_MISMATCH",
        "BATCH_RAW_RECEIPT_UNVERIFIED",
        "BATCH_REPLAY_RANGE_MISMATCH",
        "BATCH_REVIEW_REQUIRED",
        "CAPTURE_ATTESTATION_AMBIGUOUS",
        "CAPTURE_ATTESTATION_MISSING",
        "CAPTURE_ATTESTATION_REQUIRED",
        "CAPTURE_GENERATION_CHANGED",
        "CDC_COMMAND_INVALID",
        "CDC_REPLAY_UNTRUSTED_FILE",
        "CDC_SETTINGS_UNTRUSTED_FILE",
        "CDC_CONTROL_MOUNT_REQUIRED",
        "CDC_DEPENDENCY_UNAVAILABLE",
        "CDC_IN_FLIGHT_LIMIT",
        "CDC_KAFKA_CA_PATH_INVALID",
        "CDC_KAFKA_PROTOCOL_REQUIRED",
        "CDC_KAFKA_SASL_SETTINGS_INVALID",
        "CDC_KAFKA_SETTINGS_INVALID",
        "CDC_LSN_REGRESSION",
        "CDC_PLAINTEXT_REQUIRES_ISOLATED_TEST",
        "CDC_REPLAY_REQUEST_INVALID",
        "CDC_REPLAY_SOURCE_NOT_SELECTED",
        "CDC_REPLAY_TERMINAL_UNVERIFIED",
        "CDC_RUNTIME_DUPLICATE_SETTING",
        "CDC_RUNTIME_ISOLATION_REQUIRED",
        "CDC_RUNTIME_SETTINGS_INVALID",
        "CDC_RUNTIME_SOURCE_INVALID",
        "CDC_SCHEMA_ORDER_UNVERIFIED",
        "CHECKPOINT_LSN_UNVERIFIED",
        "CHECKPOINT_RECEIPTS_UNVERIFIED",
        "CONTROL_ADMIN_SSL_MODE_REQUIRED",
        "CONTROL_ADMIN_TERMINAL_REQUIRED",
        "CONTROL_RESTORED_BOUNDARY_UNVERIFIED",
        "CONTROL_RESTORED_EVIDENCE_CHANGED",
        "CONTROL_RESTORED_PENDING_BATCH",
        "CONTROL_RESTORE_PROOF_UNVERIFIED",
        "CONTROL_RESTORED_SCOPE_UNVERIFIED",
        "CONTROL_ARCHIVE_INVALID",
        "CONTROL_ARCHIVE_PATH_INVALID",
        "CONTROL_ARCHIVE_SCOPE",
        "CONTROL_ARCHIVE_TOO_LARGE",
        "CONTROL_BACKUP_CONNECTION_INVALID",
        "CONTROL_BACKUP_CONNECTION_NOT_IDLE",
        "CONTROL_BACKUP_PATH_REQUIRED",
        "CONTROL_BACKUP_WRONG_TARGET",
        "CONTROL_BATCH_INCOMPLETE",
        "CONTROL_BATCH_NOT_FOUND",
        "CONTROL_BOOTSTRAP_ADMIN_REQUIRED",
        "CONTROL_BOOTSTRAP_AUTOCOMMIT_REQUIRED",
        "CONTROL_BOOTSTRAP_BUSY",
        "CONTROL_BOOTSTRAP_DATABASE_COLLISION",
        "CONTROL_BOOTSTRAP_ROLE_COLLISION",
        "CONTROL_BOOTSTRAP_ROLE_MEMBERSHIP",
        "CONTROL_CHECKPOINT_PROOF_MISMATCH",
        "CONTROL_CHECKPOINT_REGRESSION",
        "CONTROL_CONNECTION_SETTING_INVALID",
        "CONTROL_DB_CONNECT_FAILED",
        "CONTROL_DB_OPERATION_FAILED",
        "CONTROL_DB_UNAVAILABLE",
        "CONTROL_DIAGNOSTICS_NETWORK_OVERLAP",
        "CONTROL_DIAGNOSTICS_NETWORK_UNKNOWN",
        "CONTROL_DIAGNOSTICS_PROBE_REQUIRED",
        "CONTROL_DIAGNOSTICS_SUBNET_INVALID",
        "CONTROL_HBA_ACTIVE_UNVERIFIED",
        "CONTROL_HBA_BOUNDARY_DATABASES_MISSING",
        "CONTROL_HBA_ISOLATION_UNVERIFIED",
        "CONTROL_HBA_PROBE_CONFIG_INVALID",
        "CONTROL_HBA_PROBE_WINDOW_EXPIRED",
        "CONTROL_HBA_RELOADED_DURING_PROBE",
        "CONTROL_HBA_ROLLBACK_UNVERIFIED",
        "CONTROL_HBA_UNEXPECTED_LOGIN",
        "CONTROL_IDENTIFIERS_COLLIDE",
        "CONTROL_IDENTITY_CONFLICT_NOT_OBSERVED",
        "CONTROL_IDENTITY_CONFLICT_UNPROVEN",
        "CONTROL_KEY_INVALID",
        "CONTROL_LOGICAL_BACKUP_FAILED",
        "CONTROL_LOGICAL_RESTORE_FAILED",
        "CONTROL_LOGIN_ROLE_NOT_READY",
        "CONTROL_METADATA_INVALID",
        "CONTROL_MIGRATION_HISTORY_MISMATCH",
        "CONTROL_MIGRATION_SCHEMA_OWNER",
        "CONTROL_MIGRATION_WRONG_TARGET",
        "CONTROL_NAME_INVALID",
        "CONTROL_NUMBER_INVALID",
        "CONTROL_OFFSET_RANGE_INVALID",
        "CONTROL_PARTITION_INVALID",
        "CONTROL_PARTITION_SCHEMA_CHANGED",
        "CONTROL_PHASE_INVALID",
        "CONTROL_RECEIPT_INVALID",
        "CONTROL_RECEIPT_PATH_INVALID",
        "CONTROL_REPLAY_NOT_RUNNING",
        "CONTROL_REPLAY_OUTSIDE_CHECKPOINT",
        "CONTROL_REPLAY_PENDING_MISMATCH",
        "CONTROL_RESERVED_IDENTIFIER",
        "CONTROL_RESTORE_CONFIRMATION_REQUIRED",
        "CONTROL_RESTORE_CONTENT_MISMATCH",
        "CONTROL_RESTORE_COUNTS_MISMATCH",
        "CONTROL_RESTORE_EXCLUSIVE_REQUIRED",
        "CONTROL_RESTORE_INSPECTION_FAILED",
        "CONTROL_RESTORE_SCHEMA_MISMATCH",
        "CONTROL_RESTORE_SCOPE_INVALID",
        "CONTROL_RESTORE_TARGET_NOT_EMPTY",
        "CONTROL_RESTORE_TARGET_PROOF_REQUIRED",
        "CONTROL_RESTORE_WRONG_TARGET",
        "CONTROL_SCHEMA_CHANGED",
        "CONTROL_SCHEMA_CONTRACT_INVALID",
        "CONTROL_SECRET_FILE_INVALID",
        "CONTROL_SECRET_PATH_INVALID",
        "CONTROL_SOURCE_IDENTITY_CHANGED",
        "CONTROL_SOURCE_NOT_ACTIVE",
        "CONTROL_STALE_GENERATION",
        "CONTROL_TABLE_PROOF_INVALID",
        "CONTROL_TABLE_PROOF_REQUIRED",
        "CONTROL_TABLE_UUID_INVALID",
        "CONTROL_TOPIC_IDENTITY_CHANGED",
        "CONTROL_WRITER_BUSY",
        "CONTROL_WRITER_LOCK_FAILED",
        "CONTROL_WRITER_LOCK_LOST",
        "DELIVERY_TOO_LARGE",
        "ICEBERG_EVENTS_MISSING",
        "ICEBERG_EVENT_CONTENT_MISMATCH",
        "ICEBERG_EVENT_NOT_UNIQUE",
        "ICEBERG_NON_APPEND_DESCENDANT",
        "ICEBERG_PINNED_SNAPSHOT_UNAVAILABLE",
        "ICEBERG_SCHEMA_OR_OWNER_MISMATCH",
        "ICEBERG_SNAPSHOT_UNVERIFIED",
        "ICEBERG_TABLE_UUID_CHANGED",
        "INVALID_BATCH_SIZE",
        "INVALID_DELIVERY",
        "INVALID_ICEBERG_BATCH",
        "INVALID_ICEBERG_NAMESPACE",
        "INVALID_KAFKA_POSITION",
        "INVALID_POLL_TIMEOUT",
        "INVALID_PRIMARY_KEY_CONTRACT",
        "INVALID_QUARANTINE_REASON",
        "INVALID_REPLAY_RANGE",
        "INVALID_REPLAY_REQUEST",
        "INVALID_SOURCE_ALLOWLIST",
        "INVALID_SOURCE_IDENTIFIER",
        "INVALID_SOURCE_TOPIC",
        "KAFKA_ASSIGNMENT_LOST",
        "KAFKA_CHECKPOINT_DIVERGED",
        "KAFKA_CLOSE_FAILED",
        "KAFKA_COMMIT_NOT_CONFIRMED",
        "KAFKA_COMMIT_POSITION_UNSAFE",
        "KAFKA_DELIVERY_ERROR",
        "KAFKA_DELIVERY_GAP_OR_TOPIC_DIFFERS",
        "KAFKA_METADATA_UNAVAILABLE",
        "KAFKA_OFFSET_UNVERIFIED",
        "KAFKA_POLL_FAILED",
        "KAFKA_RETENTION_GAP_OR_RESET",
        "KAFKA_TOPIC_ID_CHANGED",
        "PRIMARY_KEY_CONTRACT_CHANGED",
        "PRIMARY_KEY_CONTRACT_MISMATCH",
        "PRIMARY_KEY_CONTRACT_MISSING",
        "PRIMARY_KEY_SCHEMA_UNVERIFIED",
        "PRIMARY_KEY_UPDATE_REQUIRES_APPROVAL",
        "RAW_REPLAY_BOUND_EXCEEDED",
        "RAW_REPLAY_NOT_PROVEN",
        "RECOVERY_LSN_MISMATCH",
        "REPLAY_DESTINATION_SCOPE_MISMATCH",
        "REPLAY_SOURCE_SCOPE_MISMATCH",
        "ROW_SCHEMA_UNVERIFIED",
        "ROW_SCHEMA_VALUE_MISMATCH",
        "SCHEMA_CHANGE_REQUIRES_APPROVAL",
        "SOURCE_CONTRACT_MISMATCH",
        "SOURCE_NOT_ACTIVE",
        "STALE_CHECKPOINT_GENERATION",
        "TOPIC_ID_UNVERIFIED",
        "UNEXPECTED_KEY_CONTRACT",
        "UNSELECTED_TOPIC",
    }
)
BATCH_PHASES = frozenset(
    {"polled", "raw_committed", "bronze_committed", "checkpointed"}
)
RUNTIME_LOGGER = "infra.cdc.generic_runtime"


def approved_code(code):
    """承認済みの固定コードか、それ以外かを表す。"""
    if isinstance(code, str) and code in PUBLIC_CODES:
        return code
    return "CDC_DEPENDENCY_UNAVAILABLE"


def stop_code(error):
    """入力値・秘密・第三者SDKの本文を出力に使わない。"""
    try:
        from infra.cdc.generic_contract import BoundaryError
        from infra.cdc_control.model import ControlError
    except ImportError:
        return "CDC_DEPENDENCY_UNAVAILABLE"

    if isinstance(error, ControlError):
        return approved_code(error.code)
    if type(error) is ValueError or isinstance(error, BoundaryError):
        if len(error.args) == 1:
            return approved_code(error.args[0])
    return "CDC_DEPENDENCY_UNAVAILABLE"


class DiagnosticHandler(logging.Handler):
    """定型イベントの構造だけをプロセス出力へ通す。"""

    def emit(self, record):
        """フォーマット済み文字列や traceback を出力しない。"""
        if record.name != RUNTIME_LOGGER or not isinstance(record.args, tuple):
            return
        fields = record.args
        if record.msg == "CDC_BATCH_COMMITTED events=%s partition=%s" and (
            len(fields) == 2
            and type(fields[0]) is int
            and 1 <= fields[0] <= 1000
            and type(fields[1]) is int
            and 0 <= fields[1] < (1 << 31)
        ):
            event = {
                "event": "cdc.batch_committed",
                "events": fields[0],
                "partition": fields[1],
            }
        elif record.msg == "CDC_BATCH_STOP code=%s stage=%s" and (
            len(fields) == 2
            and isinstance(fields[1], str)
            and fields[1] in BATCH_PHASES
        ):
            event = {
                "event": "cdc.batch_stopped",
                "code": approved_code(fields[0]),
                "stage": str(fields[1]),
            }
        elif record.msg == "CDC_STOPPED" and not fields:
            event = {"event": "cdc.stopped"}
        else:
            return
        print(json.dumps(event), flush=True)


def configure_diagnostics():
    """CDCの定型イベントを許可し、外部ライブラリーの出力を消す。"""
    root = logging.getLogger()
    root.handlers[:] = [logging.NullHandler()]
    logger = logging.getLogger(RUNTIME_LOGGER)
    logger.handlers[:] = [DiagnosticHandler()]
    logger.setLevel(logging.INFO)
    logger.propagate = False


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


def run_reconciliation(sources, kafka, group_id, control_settings, namespace):
    """隔離復元に対する読取り確認。元のconsumerやDBを書き替えない。"""
    from infra.cdc.generic_storage import IcebergHistory
    from infra.cdc_control.reconcile import (
        inspection_broker,
        read_completed,
        reconcile,
    )

    if namespace.startswith("replay_"):
        raise ValueError("INVALID_ICEBERG_NAMESPACE")
    proof = read_completed(RESTORE_PROOF)
    storage = IcebergHistory(open_catalog(), namespace)
    broker = inspection_broker(kafka, group_id)
    try:
        with control_settings.connect() as conn:
            total = reconcile(conn, proof, sources, storage, broker)
    finally:
        broker.close()
    print(
        json.dumps({"event": "cdc.restore_reconciled", "partitions": total}),
        flush=True,
    )


def main(command="consume"):
    """合成・本運用とも同じ入口で、許可した資源だけを起動する。"""
    from infra.cdc_control.config import ControlSettings
    from infra.cdc_control.store import PostgresControlStore

    configure_diagnostics()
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
    if command == "reconcile-restored":
        run_reconciliation(
            sources, kafka, source["group_id"], control_settings, namespace
        )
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


def cli(args):
    """CLIの停止理由を、固定コードだけのJSONで返す。"""
    try:
        if args not in ([], ["replay"], ["reconcile-restored"]):
            raise ValueError("CDC_COMMAND_INVALID")
        main(args[0] if args else "consume")
    except Exception as error:
        # 例外の本文・設定値・原本本文をプロセス出力へ流さない。
        print(
            json.dumps(
                {
                    "event": "cdc.runtime_stopped",
                    "code": stop_code(error),
                }
            ),
            flush=True,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    cli(sys.argv[1:])
