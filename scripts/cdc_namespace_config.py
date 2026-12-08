"""CDC の環境別名前空間を検証し、実行時の論理名を一元化する。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

if __package__:
    from .cdc_table_config import read_config_bytes
else:
    from cdc_table_config import read_config_bytes

if __package__:
    from .cdc_table_config import safe_sql_identifier
    from .cdc_topic_layout import TopicLayoutError, data_topic_name
else:
    from cdc_table_config import safe_sql_identifier
    from cdc_topic_layout import TopicLayoutError, data_topic_name

SCHEMA_VERSION = 1
MAX_NAMESPACE_BYTES = 16384
MAX_TOPIC_LENGTH = 249
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
CONNECT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
KAFKA_NAME = re.compile(r"[A-Za-z0-9._-]{1,249}")
SQL_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
DNS_LABEL = re.compile(r"[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]")
RESERVED_BROKER_ALIASES = frozenset(
    {
        "localhost",
        "localdomain",
        "cdc-infrastructure-connect",
        "cdc-infrastructure-broker",
        "cdc-infrastructure-sql",
    }
)
REQUIRED_KEYS = frozenset(
    {
        "version",
        "compose_project",
        "connector_name",
        "connect_group",
        "config_topic",
        "offset_topic",
        "status_topic",
        "history_topic",
        "data_prefix",
    }
)
CONFIG_EXAMPLES = (
    Path(__file__).resolve().parents[1]
    / "infra/cdc-infrastructure/config/examples"
)
# 既定値も運用設定の台帳から読み、実装とサンプルのずれを防ぐ。
_DEFAULT_VALUES = json.loads(
    (CONFIG_EXAMPLES / "cdc-namespace-example.json").read_bytes()
)
# Docker が受け取る単位へ投影する前の資源枠です。
TUNING_KEYS = (
    "broker_cpu_millis",
    "broker_memory_mib",
    "broker_heap_min_mib",
    "broker_heap_max_mib",
    "connect_cpu_millis",
    "connect_memory_mib",
    "connect_heap_min_mib",
    "connect_heap_max_mib",
    "log_size_mib",
    "log_files",
)
INTEGER_RANGES = {
    "broker_port": (1, 65535),
    "controller_port": (1, 65535),
    "connect_rest_port": (1, 65535),
    "node_id": (0, 2147483647),
    "data_retention_ms": (1, 9223372036854775807),
    "data_retention_bytes": (-1, 9223372036854775807),
    **dict.fromkeys(TUNING_KEYS, (1, 2147483647)),
}
OPTIONAL_KEYS = frozenset(
    {"broker_alias", "resource_prefix", "legacy_secret_paths", *INTEGER_RANGES}
)


class NamespaceConfigError(ValueError):
    """設定原文を含まない CDC 名前空間の診断コード。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _metric_name(topic: str) -> str:
    """Kafka メトリクスではドットとアンダースコアを区別できない。"""
    return topic.replace(".", "_")


def _checked(value: object, pattern: re.Pattern[str], diagnostic: str) -> str:
    """設定値を診断へ連結せず、文字種と長さを制限する。"""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise NamespaceConfigError(diagnostic)
    return value


def _kafka_name(value: object, diagnostic: str) -> str:
    """Kafka 名として使えないドット単独・二重も除外する。"""
    name = _checked(value, KAFKA_NAME, diagnostic)
    if name in {".", ".."}:
        raise NamespaceConfigError(diagnostic)
    return name


@dataclass(frozen=True)
class NamespaceConfig:
    """Compose と Kafka Connect で共有する検証済みの論理名。"""

    compose_project: str
    connector_name: str
    connect_group: str
    config_topic: str
    offset_topic: str
    status_topic: str
    history_topic: str
    data_prefix: str
    broker_alias: str
    resource_prefix: str
    broker_port: int
    controller_port: int
    connect_rest_port: int
    node_id: int
    data_retention_ms: int
    data_retention_bytes: int
    broker_cpu_millis: int
    broker_memory_mib: int
    broker_heap_min_mib: int
    broker_heap_max_mib: int
    connect_cpu_millis: int
    connect_memory_mib: int
    connect_heap_min_mib: int
    connect_heap_max_mib: int
    log_size_mib: int
    log_files: int
    legacy_secret_paths: bool = True
    sha256: str | None = None

    @property
    def secret_directory(self) -> str:
        """既存 Connector に保存された FileConfigProvider 参照を維持する。"""
        return (
            "/run/stage3"
            if self.legacy_secret_paths
            else "/run/foundation-cdc"
        )

    @property
    def sql_properties(self) -> str:
        return self.secret_directory + "/sql.properties"

    @property
    def truststore(self) -> str:
        return self.secret_directory + "/sql-truststore.p12"

    @property
    def bootstrap(self) -> str:
        """Broker と履歴クライアントが共有する内部接続先。"""
        return f"{self.broker_alias}:{self.broker_port}"

    @property
    def quorum_voter(self) -> str:
        """単一ノード構成で照合する KRaft の投票者。"""
        return f"{self.node_id}@{self.broker_alias}:{self.controller_port}"

    @property
    def connect_listener(self) -> str:
        """管理 API をコンテナ内ループバックに限定する。"""
        return f"http://127.0.0.1:{self.connect_rest_port}"

    @property
    def effective_sha256(self) -> str:
        """ファイル順序・整形差に依存しない実効的な名前空間証跡。"""
        # CPU、メモリ、ログの上限は同じ資源に適用できる運用設定です。
        # これらの変更で既存のCDC履歴やoffsetの証跡を失効させません。
        identity = {
            "compose_project": self.compose_project,
            "resource_prefix": self.resource_prefix,
            "bootstrap": self.bootstrap,
            "quorum_voter": self.quorum_voter,
            "connect_listener": self.connect_listener,
            "connect_group": self.connect_group,
            "connector_name": self.connector_name,
            "infrastructure_topics": self.infrastructure_topics,
            "data_prefix": self.data_prefix,
            "data_retention_ms": self.data_retention_ms,
            "data_retention_bytes": self.data_retention_bytes,
        }
        normalized = json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("ascii")
        return hashlib.sha256(normalized).hexdigest()

    @property
    def infrastructure_topics(self) -> tuple[str, str, str, str]:
        """config、offset、status、history の順に基盤 topic を返す。"""
        return (
            self.config_topic,
            self.offset_topic,
            self.status_topic,
            self.history_topic,
        )

    def data_topic(self, database: str, schema: str, table: str) -> str:
        """検証済み選択から Debezium のデータ topic 名を組み立てる。"""
        if not all(
            safe_sql_identifier(item) for item in (database, schema, table)
        ):
            raise NamespaceConfigError("CDC_DATA_TOPIC_INVALID_SOURCE")
        try:
            return data_topic_name(
                self.data_prefix, database, f"{schema}.{table}"
            )
        except TopicLayoutError:
            raise NamespaceConfigError("CDC_DATA_TOPIC_TOO_LONG") from None

    def expected_data_topics(
        self, database: str, tables: tuple[tuple[str, str], ...]
    ) -> tuple[str, ...]:
        """選択済みテーブルを topic に変換し、表同士の衝突も拒否する。"""
        topics = tuple(
            sorted(
                self.data_topic(database, schema, table)
                for schema, table in tables
            )
        )
        metric_names = {_metric_name(topic) for topic in topics}
        if len(metric_names) != len(topics) or metric_names.intersection(
            _metric_name(topic) for topic in self.infrastructure_topics
        ):
            raise NamespaceConfigError("CDC_DATA_TOPIC_COLLISION")
        return topics


def _compose_cpus(millis: int) -> str:
    """ミリCPUを丸めずComposeの小数CPUへ変換する。"""
    whole, fraction = divmod(millis, 1000)
    return f"{whole}.{fraction:03d}".rstrip("0").rstrip(".")


def namespace_environment(namespace: NamespaceConfig) -> dict[str, str]:
    """検証済みの名前だけをComposeの非秘密入力へ投影する。"""
    return {
        "CDC_INFRA_COMPOSE_PROJECT": namespace.compose_project,
        "CDC_INFRA_RESOURCE_PREFIX": namespace.resource_prefix,
        "CDC_INFRA_BROKER_ALIAS": namespace.broker_alias,
        "CDC_INFRA_BROKER_PORT": str(namespace.broker_port),
        "CDC_INFRA_CONTROLLER_PORT": str(namespace.controller_port),
        "CDC_INFRA_CONNECT_REST_PORT": str(namespace.connect_rest_port),
        "CDC_INFRA_NODE_ID": str(namespace.node_id),
        "CDC_INFRA_SECRET_DIRECTORY": namespace.secret_directory,
        "CDC_INFRA_CONNECT_GROUP": namespace.connect_group,
        "CDC_INFRA_CONFIG_TOPIC": namespace.config_topic,
        "CDC_INFRA_OFFSET_TOPIC": namespace.offset_topic,
        "CDC_INFRA_STATUS_TOPIC": namespace.status_topic,
        "CDC_INFRA_BROKER_CPUS": _compose_cpus(namespace.broker_cpu_millis),
        "CDC_INFRA_CONNECT_CPUS": _compose_cpus(namespace.connect_cpu_millis),
        **{
            "CDC_INFRA_" + key.upper(): str(getattr(namespace, key))
            for key in TUNING_KEYS
            if not key.endswith("_cpu_millis")
        },
    }


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """JSON の同名キーを後勝ちで処理しない。"""
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise NamespaceConfigError("CDC_NAMESPACE_DUPLICATE_KEY")
        values[key] = value
    return values


def parse_namespace_config(data: bytes) -> NamespaceConfig:
    """UTF-8 JSON から、設定済みの名前空間と証跡を組み立てる。"""
    if len(data) > MAX_NAMESPACE_BYTES:
        raise NamespaceConfigError("CDC_NAMESPACE_TOO_LARGE")
    try:
        values = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object
        )
    except NamespaceConfigError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_JSON") from None
    if not isinstance(values, dict):
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_KEYS")
    keys = values.keys()
    if not REQUIRED_KEYS <= keys or keys - REQUIRED_KEYS - OPTIONAL_KEYS:
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_KEYS")
    if (
        type(values["version"]) is not int
        or values["version"] != SCHEMA_VERSION
    ):
        raise NamespaceConfigError("CDC_NAMESPACE_UNSUPPORTED_VERSION")

    broker_alias = _checked(
        values.get("broker_alias", _DEFAULT_VALUES["broker_alias"]),
        DNS_LABEL,
        "CDC_NAMESPACE_INVALID_BROKER_ALIAS",
    )
    if broker_alias in RESERVED_BROKER_ALIASES:
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_BROKER_ALIAS")
    integers = {}
    for key, (minimum, maximum) in INTEGER_RANGES.items():
        value = values.get(key, _DEFAULT_VALUES[key])
        if type(value) is not int or not minimum <= value <= maximum:
            raise NamespaceConfigError("CDC_NAMESPACE_INTEGER_OUT_OF_RANGE")
        integers[key] = value
    if integers["data_retention_bytes"] == 0:
        raise NamespaceConfigError("CDC_NAMESPACE_INTEGER_OUT_OF_RANGE")
    for kind in ("broker", "connect"):
        if not (
            integers[kind + "_heap_min_mib"]
            <= integers[kind + "_heap_max_mib"]
            < integers[kind + "_memory_mib"]
        ):
            raise NamespaceConfigError("CDC_NAMESPACE_HEAP_OUTSIDE_MEMORY")
    if integers["broker_port"] == integers["controller_port"]:
        raise NamespaceConfigError("CDC_NAMESPACE_BROKER_PORT_COLLISION")
    legacy_paths = values.get("legacy_secret_paths", True)
    if type(legacy_paths) is not bool:
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_SECRET_PATH_MODE")
    config = NamespaceConfig(
        compose_project=_checked(
            values["compose_project"],
            PROJECT,
            "CDC_NAMESPACE_INVALID_COMPOSE_PROJECT",
        ),
        connector_name=_checked(
            values["connector_name"],
            CONNECT_NAME,
            "CDC_NAMESPACE_INVALID_CONNECTOR_NAME",
        ),
        connect_group=_kafka_name(
            values["connect_group"], "CDC_NAMESPACE_INVALID_CONNECT_GROUP"
        ),
        config_topic=_kafka_name(
            values["config_topic"], "CDC_NAMESPACE_INVALID_TOPIC"
        ),
        offset_topic=_kafka_name(
            values["offset_topic"], "CDC_NAMESPACE_INVALID_TOPIC"
        ),
        status_topic=_kafka_name(
            values["status_topic"], "CDC_NAMESPACE_INVALID_TOPIC"
        ),
        history_topic=_kafka_name(
            values["history_topic"], "CDC_NAMESPACE_INVALID_TOPIC"
        ),
        data_prefix=_checked(
            values["data_prefix"],
            CONNECT_NAME,
            "CDC_NAMESPACE_INVALID_DATA_PREFIX",
        ),
        broker_alias=broker_alias,
        resource_prefix=_checked(
            values.get("resource_prefix", values["compose_project"]),
            PROJECT,
            "CDC_NAMESPACE_INVALID_RESOURCE_PREFIX",
        ),
        **integers,
        legacy_secret_paths=legacy_paths,
        sha256=hashlib.sha256(data).hexdigest(),
    )
    if config.data_prefix.startswith("__"):
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_DATA_PREFIX")
    if any(topic.startswith("__") for topic in config.infrastructure_topics):
        raise NamespaceConfigError("CDC_NAMESPACE_INVALID_TOPIC")
    metrics = {_metric_name(topic) for topic in config.infrastructure_topics}
    prefix = _metric_name(config.data_prefix) + "_"
    if len(metrics) != len(config.infrastructure_topics) or any(
        item.startswith(prefix) for item in metrics
    ):
        raise NamespaceConfigError("CDC_NAMESPACE_TOPIC_COLLISION")
    return config


def load_namespace_config(
    path: Path, *, private_root: Path | None = None
) -> NamespaceConfig:
    """リンクを辿らず、絶対パスの通常ファイルから名前空間を読む。"""
    return parse_namespace_config(
        read_config_bytes(
            path,
            max_bytes=MAX_NAMESPACE_BYTES,
            error_factory=NamespaceConfigError,
            code_prefix="CDC_NAMESPACE",
            private_root=private_root,
        )
    )


# 旧形式の既存資源へ接続する場合だけ、同じ識別子を保つ。
DEFAULT_NAMESPACE = replace(
    load_namespace_config(CONFIG_EXAMPLES / "cdc-namespace-example.json"),
    sha256=None,
)
LEGACY_NAMESPACE = replace(
    load_namespace_config(CONFIG_EXAMPLES / "cdc-namespace-existing.json"),
    sha256=None,
)
