#!/usr/bin/env python3
"""Foundation R専用CDCの隔離構成と固定契約を照合する。

既存コネクターやトピックを更新・削除せず、観測に失敗したときは停止する。
"""

import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tarfile import TarError

import cdc_infrastructure_local as local_images
from cdc_config_layout import PathLayoutError, resolve_layout
from cdc_infrastructure_images import (
    ImageError,
    inspect_command,
    local_tag,
    require_manifest_descriptor,
    verify_archive,
    verify_engine_inspection,
)
from cdc_infrastructure_records import (
    FIELD,
    LIMIT,
    RECORD,
    RecordProofError,
    framed_digest,
    read_arguments,
    read_frame_json,
)
from cdc_namespace_config import (
    DEFAULT_NAMESPACE,
    LEGACY_NAMESPACE,
    NamespaceConfig,
    NamespaceConfigError,
    load_namespace_config,
    namespace_environment,
)
from cdc_operator_config import OperatorConfigError, load_operator_config
from cdc_table_config import (
    TableConfigError,
    load_table_config,
    read_config_bytes,
)
from cdc_topic_layout import TopicLayoutError, topic_layout

ROOT = Path(__file__).resolve().parents[1]
PROJECT = LEGACY_NAMESPACE.compose_project
PREFIX = LEGACY_NAMESPACE.data_prefix
RESOURCE_PREFIX = LEGACY_NAMESPACE.resource_prefix
BROKER = "cdc-infrastructure-broker"
CONNECT = "cdc-infrastructure-connect"
CONNECTOR = LEGACY_NAMESPACE.connector_name
HISTORY = LEGACY_NAMESPACE.history_topic
# 登録済みConnectorのschema history bootstrapと同じ永続接続先。
BOOTSTRAP = LEGACY_NAMESPACE.bootstrap
SQL_PROPERTIES = LEGACY_NAMESPACE.sql_properties
TRUSTSTORE = LEGACY_NAMESPACE.truststore
# Debezium 3.7.1.Finalは既定正規表現を再コンパイルする際に
# CASE_INSENSITIVEを失う。既定の全候補を保ち、フラグを式に埋め込む。
SQL_LOG_SANITIZE_PATTERN = (
    r"(?i).*secret$|.*password$|.*sasl\.jaas\.config$|"
    r".*basic\.auth\.user\.info|.*registry\.auth\.client-secret|"
    r".*credentials\.json$|.*connectionstring$|.*connection\.string$"
)
SQL_INPUT_PROBE = ROOT / "infra/cdc-infrastructure/private-sql-check.sh"
TLS_MODE_KEY = "SQL_TRUST_SERVER_CERTIFICATE"
AUTO_TOPIC_KEY = "CONNECT_TOPIC_CREATION_ENABLE"
VERIFIED_TLS_KEYS = frozenset(("SQL_CERT_HOST", "TRUSTSTORE_FILE"))
IMAGE_KEYS = ("KAFKA_IMAGE", "CONNECT_IMAGE")
REQUIRED_KEYS = frozenset(
    (
        *IMAGE_KEYS,
        "CLUSTER_ID",
        "SQL_HOST",
        "SQL_PORT",
        "SQL_DATABASE",
        "SQL_PROPERTIES_FILE",
    )
)
ENV_PREFIX = "CDC_INFRA_"
# 移行リリースのみ受け付け、次のリリースで削除する。Compose直起動は新名を使う。
LEGACY_ENV_PREFIX = "CDC_STAGE3_"
DIGEST = r"sha256:[a-f0-9]{64}"
REFERENCE = r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_.-]+)?@" + DIGEST
IDENT = r"[A-Za-z][A-Za-z0-9_]{0,62}"
DNS = r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
CONNECTOR_CLASS = "io.debezium.connector.sqlserver.SqlServerConnector"
BROKER_NATIVE = {
    "__consumer_offsets",
    "__transaction_state",
    "__cluster_metadata",
}
COMPACT = {
    "cleanup.policy": "compact",
    "retention.ms": "-1",
    "retention.bytes": "-1",
}
HISTORY_SETTINGS = {
    "cleanup.policy": "delete",
    "retention.ms": "-1",
    "retention.bytes": "-1",
}
CDC_SETTINGS = {
    "cleanup.policy": "delete",
    "retention.ms": str(LEGACY_NAMESPACE.data_retention_ms),
    "retention.bytes": "-1",
}


class StageError(ValueError):
    """資格情報や接続先を含めない固定診断。"""


class BootstrapStatePending(StageError):
    """初回snapshotや確定した変更を待つ間だけ発生する状態。"""


def refuse_incomplete_topics(expected, actual, prefix, *, initialize):
    """設定済みのtopic名と実在名だけを表示して、修復せず停止する。"""
    expected = set(expected)
    actual = {
        name for name in actual if re.fullmatch(r"[A-Za-z0-9._-]{1,249}", name)
    }
    present_data = sorted(
        name for name in actual if name.startswith(prefix + ".")
    )
    details = {
        "expected_topics": sorted(expected),
        "actual_topics": sorted(actual),
        "missing_topics": sorted(expected - actual),
        "existing_data_topics": present_data,
        "reason": (
            "existing_or_partial_cluster"
            if initialize
            else "initialization_not_requested"
        ),
        "next_action": (
            "verify namespace and restore the original topics or volumes; "
            "only initialize a separate empty cluster, with Connect stopped"
        ),
    }
    raise StageError(
        "TOPICS_INCOMPLETE_NO_REPAIR " + json.dumps(details, sort_keys=True)
    )


def insist(condition, code):
    """不明・不一致を成功と推定しない。"""
    if not condition:
        raise StageError(code)


def private_file(path, code, *, owner=None, mode=None):
    """実ファイルを明示し、他のユーザーからの読書きを拒む。"""
    insist(path.is_absolute() and path.resolve() == path, code)
    attributes = path.lstat()
    insist(
        stat.S_ISREG(attributes.st_mode)
        and attributes.st_mode & stat.S_IRUSR
        and attributes.st_mode & 0o077 == 0
        and (mode is None or stat.S_IMODE(attributes.st_mode) == mode)
        and attributes.st_uid == (os.getuid() if owner is None else owner),
        code,
    )


def trust_server_certificate(values):
    """明示的な小文字trueの隔離PoCだけで証明書照合を省く。"""
    mode = values.get(TLS_MODE_KEY, "false")
    insist(mode in {"false", "true"}, "SQL_TLS_MODE_INVALID")
    return mode == "true"


def insists_auto_topic_setting(values):
    """Broker全体ではなくConnectだけに許す明示的な設定。"""
    insist(
        values.get(AUTO_TOPIC_KEY, "false") in {"true", "false"},
        "CDC_AUTO_TOPIC_SETTING_INVALID",
    )
    return values.get(AUTO_TOPIC_KEY, "false") == "true"


def read_settings(path, *, private_root=None):
    """Composeと同じ、展開のない限定envファイルだけを受理する。"""
    path = path.absolute()
    private_file(path, "PRIVATE_SETTINGS_REQUIRED")
    values = {}
    seen = set()
    if private_root is None:
        body = path.read_text(encoding="utf-8")
    else:
        body = read_config_bytes(
            path,
            max_bytes=64 * 1024,
            error_factory=StageError,
            code_prefix="CDC_OPERATOR_ENV_FILE",
            private_root=private_root,
        ).decode("utf-8")
    for raw in body.splitlines():
        if not raw or raw.startswith("#"):
            continue
        line = re.fullmatch(
            rf"({ENV_PREFIX}|{LEGACY_ENV_PREFIX})([A-Z_]+)="
            r"([A-Za-z0-9_.:/@-]+)",
            raw,
        )
        insist(line is not None, "INVALID_SETTINGS_LINE")
        prefix, key, value = line.groups()
        identity = (prefix, key)
        insist(identity not in seen, "DUPLICATE_SETTINGS_KEY")
        seen.add(identity)
        insist(
            key not in values or values[key] == value,
            "SETTINGS_ALIAS_CONFLICT",
        )
        values[key] = value
    poc = trust_server_certificate(values)
    expected = REQUIRED_KEYS | (set() if poc else VERIFIED_TLS_KEYS)
    insist(
        values.keys() - {TLS_MODE_KEY, AUTO_TOPIC_KEY} == expected,
        "SETTINGS_KEYS_MISMATCH",
    )
    insists_auto_topic_setting(values)
    cluster = values["CLUSTER_ID"]
    insist(
        re.fullmatch(r"[A-Za-z0-9_-]{22}", cluster)
        and base64.urlsafe_b64encode(base64.urlsafe_b64decode(cluster + "=="))
        .decode()
        .rstrip("=")
        == cluster
        and base64.urlsafe_b64decode(cluster + "==") != bytes(16),
        "INVALID_CLUSTER_ID",
    )
    for key in ("SQL_HOST",) if poc else ("SQL_HOST", "SQL_CERT_HOST"):
        insist(re.fullmatch(DNS, values[key]), "INVALID_SQL_HOST")
    insist(
        values["SQL_PORT"].isdecimal()
        and 1 <= int(values["SQL_PORT"]) <= 65535,
        "INVALID_SQL_PORT",
    )
    insist(
        values["SQL_HOST"].casefold().rstrip(".")
        not in {"localhost", BROKER, CONNECT},
        "SQL_HOST_NOT_DEDICATED",
    )
    db = values["SQL_DATABASE"]
    insist(
        re.fullmatch(IDENT, db)
        and db.casefold() not in {"master", "model", "msdb", "tempdb"},
        "INVALID_SQL_DATABASE",
    )
    inputs = ("SQL_PROPERTIES_FILE",)
    if not poc:
        inputs += ("TRUSTSTORE_FILE",)
    for key in inputs:
        private_file(
            Path(values[key]),
            "PRIVATE_SQL_INPUT_REQUIRED",
            owner=1001,
            mode=0o600,
        )
    return values


def legacy_demo_rows():
    """既存デモの公開マッピングだけを読み、汎用登録から分離する。"""
    path = (
        ROOT
        / "infra/cdc-infrastructure/config/examples"
        / "cdc-legacy-demo-map.json"
    )
    document = json.loads(path.read_bytes(), object_pairs_hook=unique_json)
    insist(
        type(document) is dict
        and set(document) == {"version", "tables"}
        and type(document["version"]) is int
        and document["version"] == 1
        and type(document["tables"]) is list
        and bool(document["tables"]),
        "CANONICAL_DEMO_MAP_INVALID",
    )
    rows = document["tables"]
    names = set()
    targets = set()
    for row in rows:
        insist(
            type(row) is dict
            and set(row) == {"schema", "table", "target", "columns"}
            and all(
                isinstance(row[key], str) and re.fullmatch(IDENT, row[key])
                for key in ("schema", "table", "target")
            )
            and type(row["columns"]) is list
            and bool(row["columns"])
            and all(
                isinstance(col, str) and re.fullmatch(IDENT, col)
                for col in row["columns"]
            )
            and len(row["columns"]) == len(set(row["columns"])),
            "CANONICAL_DEMO_MAP_INVALID",
        )
        name = (row["schema"], row["table"])
        insist(
            name not in names and row["target"] not in targets,
            "CANONICAL_DEMO_MAP_INVALID",
        )
        names.add(name)
        targets.add(row["target"])
    return rows


def sequence_map(database):
    """公開済みのデモ下流マップを保ち、任意Captureの宛先は推測しない。"""
    path = ROOT / "medallion/sources.json"
    document = json.loads(path.read_bytes(), object_pairs_hook=unique_json)
    targets = {
        item["table"]: set(item["columns"]) for item in document["sources"]
    }
    mapping = {}
    for row in legacy_demo_rows():
        schema, table, target = row["schema"], row["table"], row["target"]
        columns = {column: column for column in row["columns"]}
        insist(set(columns) == targets.get(target), "CANONICAL_TARGET_SHAPE")
        mapping[f"{PREFIX}.{database}.{schema}.{table}"] = {
            "target_table": target,
            "source_schema": schema,
            "source_table": table,
            "columns": columns,
        }
    return mapping


def topic_contract(database):
    """固定6表の正準ルーティングと内部ログ契約を生成する。"""
    topics = {
        PREFIX + "-connect-" + purpose: dict(COMPACT)
        for purpose in ("config", "offset", "status")
    }
    topics[HISTORY] = dict(HISTORY_SETTINGS)
    for name in sequence_map(database):
        topics[name] = dict(CDC_SETTINGS)
    return topics


def connector_contract(
    values,
    selection=None,
    *,
    discover_schema=False,
    namespace=LEGACY_NAMESPACE,
):
    """SQLパスワードをREST・Kafka設定に埋め込まず設定を作る。"""
    db = values["SQL_DATABASE"]
    captures = []
    columns = []
    if selection is None:
        for row in legacy_demo_rows():
            qualified = row["schema"] + "." + row["table"]
            captures.append(re.escape(qualified))
            columns.extend(
                re.escape(qualified + "." + column)
                for column in row["columns"]
            )
    poc = trust_server_certificate(values)
    config = {
        "name": namespace.connector_name,
        "connector.class": CONNECTOR_CLASS,
        "tasks.max": "1",
        "database.hostname": values["SQL_HOST"],
        "database.port": values["SQL_PORT"],
        "database.names": db,
        "database.user": "${file:" + namespace.sql_properties + ":user}",
        "database.password": "${file:"
        + namespace.sql_properties
        + ":password}",
        "custom.sanitize.pattern": SQL_LOG_SANITIZE_PATTERN,
        "topic.prefix": namespace.data_prefix,
        "table.include.list": ",".join(captures),
        "column.include.list": ",".join(columns),
        "schema.history.internal.kafka.bootstrap.servers": namespace.bootstrap,
        "schema.history.internal.kafka.topic": namespace.history_topic,
        "schema.history.internal.store.only.captured.tables.ddl": "true",
        "schema.history.internal.store.only.captured.databases.ddl": "true",
        "snapshot.mode": "initial",
        "snapshot.isolation.mode": "read_committed",
        "data.query.mode": "function",
        "include.schema.changes": "false",
        "tombstones.on.delete": "true",
        "decimal.handling.mode": "string",
        "time.precision.mode": "adaptive",
        "driver.encrypt": "true",
        "driver.trustServerCertificate": "true" if poc else "false",
        "key.converter": "org.apache.kafka.connect.json.JsonConverter",
        "key.converter.schemas.enable": "false",
        "value.converter": "org.apache.kafka.connect.json.JsonConverter",
        "value.converter.schemas.enable": "false",
        "event.processing.failure.handling.mode": "fail",
        "event.converting.failure.handling.mode": "fail",
    }

    if selection is not None:
        insist(selection.database == db, "CDC_TABLE_DATABASE_MISMATCH")
        # 対象表は設定で選び、サンプル列の制約を新しい表へ適用しない。
        config["table.include.list"] = selection.table_include_list
        del config["column.include.list"]
        if insists_auto_topic_setting(values):
            config.update(
                {
                    "topic.creation.default.replication.factor": "1",
                    "topic.creation.default.partitions": "1",
                    **{
                        f"topic.creation.default.{key}": value
                        for key, value in data_topic_policy(namespace).items()
                    },
                }
            )
        if discover_schema:
            # 隔離された専用DBだけを初回履歴の対象とする明示設定。
            # 既存Connectorの履歴モード変更や実データのCapture拡大とは別。
            config[
                "schema.history.internal.store.only.captured.tables.ddl"
            ] = "false"
    else:
        insist(not discover_schema, "CDC_DISCOVERY_REQUIRES_TABLE_CONFIG")
        insist(
            not insists_auto_topic_setting(values),
            "CDC_AUTO_TOPIC_REQUIRES_TABLE_SELECTION",
        )

    if not poc:
        config.update(
            {
                "driver.hostNameInCertificate": values["SQL_CERT_HOST"],
                "driver.trustStore": namespace.truststore,
                "driver.trustStorePassword": "${file:"
                + namespace.sql_properties
                + ":truststorePassword}",
            }
        )
    return config


def compose_files(values):
    """共通Composeと証明書照合用のマウントを組み合わせる。"""
    files = ["--file", str(ROOT / "compose.cdc.infrastructure.yaml")]
    if not trust_server_certificate(values):
        files += [
            "--file",
            str(ROOT / "compose.cdc.infrastructure.verified-tls.yaml"),
        ]
    return files


def hosted_fixture(environment):
    """一時CIタグは、このプロジェクトの使い捨てランナーだけで許可する。"""
    if (
        environment.get("GITHUB_ACTIONS") != "true"
        or environment.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or environment.get("RUNNER_OS") != "Linux"
        or environment.get("GITHUB_REPOSITORY", "").casefold()
        != "hiromura16/lakehouse-foundation-r"
    ):
        return False
    event_name = environment.get("GITHUB_EVENT_NAME")
    if event_name == "push":
        return True
    if event_name == "workflow_dispatch":
        # 手動の全検査も、mainに置いた専用Actionsファイルから実行する。
        return (
            environment.get("GITHUB_REF") == "refs/heads/main"
            and environment.get("GITHUB_WORKFLOW_REF", "").casefold()
            == "hiromura16/lakehouse-foundation-r/.github/workflows/"
            "cdc-infrastructure.yml@refs/heads/main"
        )
    if event_name != "pull_request":
        return False
    event = json.loads(Path(environment["GITHUB_EVENT_PATH"]).read_bytes())
    return (
        event["pull_request"]["head"]["repo"]["full_name"].casefold()
        == "hiromura16/lakehouse-foundation-r"
    )


def archive_selection(path):
    """外部保管の承認済みreceiptと2イメージのOCI生バイトを照合する。"""
    path = path.absolute()
    private_file(path, "APPROVED_OCI_RECEIPT_REQUIRED")
    with path.open("rb") as stream:
        raw = stream.read(16 * 1024 + 1)
    insist(len(raw) <= 16 * 1024, "OCI_RECEIPT_TOO_LARGE")
    records = json.loads(raw, object_pairs_hook=unique_json)
    insist(
        type(records) is dict and set(records) == {"kafka", "connect"},
        "OCI_RECEIPT_INVALID",
    )
    selected = {}
    for role, record in records.items():
        insist(
            type(record) is dict
            and set(record) == {"path", "archive_sha256", "manifest", "config"}
            and isinstance(record["path"], str)
            and all(
                isinstance(record[key], str)
                and re.fullmatch(DIGEST, record[key])
                for key in ("archive_sha256", "manifest", "config")
            ),
            "OCI_RECEIPT_INVALID",
        )
        archive = Path(record["path"])
        private_file(archive, "PRIVATE_OCI_ARCHIVE_REQUIRED")
        try:
            proof = verify_archive(
                archive,
                record["archive_sha256"][7:],
                record["manifest"],
                record["config"],
            )
        except (ImageError, ValueError, EOFError, TarError) as error:
            raise StageError("OCI_ARCHIVE_NOT_VERIFIED") from error
        insist(
            proof
            == (
                record["archive_sha256"],
                record["manifest"],
                record["config"],
            ),
            "OCI_ARCHIVE_NOT_VERIFIED",
        )
        selected[role.upper() + "_IMAGE"] = {
            "config": record["config"],
            "manifest": record["manifest"],
        }
    return selected


def image_selection(values, environment, *, offline=None, local_poc=False):
    """管理registry、承認済みOCI、CI一時aliasの選定を分ける。"""
    selected = {}
    for key in IMAGE_KEYS:
        label = key.removesuffix("_IMAGE").lower()
        reference = values[key]
        prefix = ENV_PREFIX + key.removesuffix("_IMAGE") + "_CI_IMAGE_"
        ci_config = environment.get(prefix + "CONFIG")
        ci_manifest = environment.get(prefix + "MANIFEST")
        if local_poc:
            insist(offline is None, "LOCAL_POC_MODE_CONFLICT")
            local_images.check_reference(key, reference, environment)
            selected[key] = None
        elif offline is not None:
            insist(not (ci_config or ci_manifest), "OCI_AND_CI_MODE_CONFLICT")
            approved = offline[key]
            config = approved["config"]
            insist(
                reference
                in {
                    local_tag(label, "oci", config),
                    local_tag(label, "oci", config, legacy_oci=True),
                },
                "APPROVED_OCI_TAG_MISMATCH",
            )
            selected[key] = approved
        elif ci_config or ci_manifest:
            insist(hosted_fixture(environment), "CI_IMAGE_FORBIDDEN")
            insist(
                ci_config
                and ci_manifest
                and re.fullmatch(DIGEST, ci_config)
                and re.fullmatch(DIGEST, ci_manifest)
                and ci_config != ci_manifest
                and reference == local_tag(label, "ci", ci_config),
                "CI_IMAGE_PROOF_MISMATCH",
            )
            selected[key] = {"config": ci_config, "manifest": ci_manifest}
        else:
            insist(
                re.fullmatch(REFERENCE, reference),
                "IMAGE_NOT_IMMUTABLE",
            )
            selected[key] = None
    return selected


def call(args, environment, *, data=None, raw=False):
    """引数・応答・標準エラーを出さず、出力を内部で比較する。"""
    try:
        completed = subprocess.run(
            args,
            input=data,
            text=not raw,
            capture_output=True,
            timeout=30,
            env=environment,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise StageError("CDC_INFRA_COMMAND_TIMEOUT") from error
    except OSError as error:
        raise StageError("CDC_INFRA_COMMAND_UNAVAILABLE") from error
    return completed.returncode, completed.stdout, completed.stderr


def wait_until(test, code, *, seconds=120, delay=2):
    """成功条件だけを待ち、明示異常は直ちに呼出側へ返す。"""
    deadline = time.monotonic() + seconds
    while True:
        if test():
            return
        if time.monotonic() >= deadline:
            raise StageError(code)
        time.sleep(delay)


def java_safe(output):
    """JDK 21の修正レベルと実際のbuildを照合する。"""
    match = re.search(r'\bversion "21\.0\.(\d+)(?:\.(\d+))?"', output)
    build = re.search(r"\(build 21\.0\.\d+(?:\.\d+)?\+(\d+)", output)
    return bool(
        match
        and build
        and (int(match[1]), int(match[2] or "0"), int(build[1])) >= (13, 1, 2)
    )


class Runtime:
    """専用Composeの所有コンテナだけを検証・操作する。"""

    def __init__(
        self,
        env_file,
        values,
        *,
        offline=None,
        local_poc=False,
        namespace=LEGACY_NAMESPACE,
    ):
        """Compose変数をシェル環境から上書きさせない。"""
        self.namespace = namespace
        self.namespace_containers = {}
        # 明示設定の資源変更は状態証跡のハッシュを変えず、実効設定を照合する。
        self.managed_namespace = namespace.sha256 is not None
        self.bootstrap = namespace.bootstrap
        self.values = values
        self.local_poc = local_poc
        self.local_poc_images = {}
        self.local_poc_containers = {}
        self.images = image_selection(
            values, os.environ, offline=offline, local_poc=local_poc
        )
        self.environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(
                (
                    ENV_PREFIX,
                    LEGACY_ENV_PREFIX,
                    "COMPOSE_",
                    "DOCKER_HOST",
                    "DOCKER_CONTEXT",
                )
            )
        }
        self.environment.update(
            {ENV_PREFIX + key: value for key, value in values.items()}
        )
        self.environment.update(namespace_environment(namespace))
        self.docker = (
            ["docker", "--host", "unix:///var/run/docker.sock"]
            if local_poc
            else ["docker", "--context", "default"]
        )
        self.compose = [
            *self.docker,
            "compose",
            *compose_files(values),
            "--env-file",
            str(env_file.absolute()),
            "--project-name",
            self.namespace.compose_project,
            "--profile",
            "cdc-infrastructure",
        ]

    def require_fresh_compose_scope(self):
        """既存の他プロジェクト・停止済みコンテナ・永続資源を再利用しない。"""
        label = (
            "label=com.docker.compose.project="
            + self.namespace.compose_project
        )
        prefix = self.namespace.resource_prefix
        for kind, flags, names in (
            ("container", ["--all"], set()),
            (
                "network",
                [],
                {f"{prefix}_{suffix}" for suffix in ("broker", "sql_egress")},
            ),
            (
                "volume",
                [],
                {
                    f"{prefix}_{suffix}"
                    for suffix in (
                        "broker_log",
                        "broker_secrets",
                        "broker_config",
                        "connect_data",
                        "connect_logs",
                        "connect_config",
                    )
                },
            ),
        ):
            code, owned, _ = call(
                [
                    *self.docker,
                    kind,
                    "ls",
                    *flags,
                    "--quiet",
                    "--filter",
                    label,
                ],
                self.environment,
            )
            insist(code == 0, "CDC_BOOTSTRAP_SCOPE_UNVERIFIED")
            insist(not owned.split(), "CDC_BOOTSTRAP_PROJECT_NOT_EMPTY")
            if names:
                code, observed, _ = call(
                    [*self.docker, kind, "ls", "--format", "{{.Name}}"],
                    self.environment,
                )
                insist(code == 0, "CDC_BOOTSTRAP_SCOPE_UNVERIFIED")
                insist(
                    names.isdisjoint(observed.splitlines()),
                    "CDC_BOOTSTRAP_RESOURCE_ALREADY_EXISTS",
                )

    def compose_start(self, service):
        """起動は承認済みローカルIDまたは検証済みの参照だけを使用する。"""
        environment = self.environment.copy()
        if self.local_poc:
            environment.update(
                {
                    ENV_PREFIX + key: identity
                    for key, identity in self.local_poc_images.items()
                }
            )
        code, _, _ = call(
            [
                *self.compose,
                "up",
                "-d",
                "--no-deps",
                "--no-recreate",
                "--no-build",
                "--pull",
                "never",
                service,
            ],
            environment,
        )
        insist(code == 0, "CDC_BOOTSTRAP_SERVICE_START_FAILED")

    def require_bootstrap_worker_absent(self):
        """停止中の旧workerも初回構築として自動操作しない。"""
        code, found, _ = call(
            [*self.compose, "ps", "--all", "--quiet", CONNECT],
            self.environment,
        )
        insist(code == 0, "CDC_BOOTSTRAP_CONNECT_PRESENCE_UNVERIFIED")
        insist(not found.strip(), "CDC_BOOTSTRAP_CONNECT_ALREADY_EXISTS")

    def local_poc_environment(self):
        """ローカルPoC検査へサイト設定やホストの環境変数を渡さない。"""
        return {
            key: value
            for key, value in self.environment.items()
            if key in {"PATH", "HOME", "LANG", "LC_ALL"}
        }

    def local_poc_call(self, args, *, raw=False):
        """サイト設定を渡さずにローカルデーモンを呼ぶ。"""
        return call(
            [*self.docker, *args], self.local_poc_environment(), raw=raw
        )

    def local_poc_plugin_tree(self, ident, root):
        """起動前のConnectからプラグインの静的な証拠だけを取得する。"""
        return local_images.copy_plugin_tree(
            self.docker, self.local_poc_environment(), ident, root
        )

    def approve_local_poc(self, env_file, *, plan):
        """planで記録したHEADと両方のイメージIDからの逸脱を拒否する。"""
        image_lock = env_file.absolute().with_name("local-poc-image-lock.json")
        legacy_lock = env_file.absolute().with_name(
            env_file.name + ".local-poc.json"
        )
        has_lock = image_lock.exists() or image_lock.is_symlink()
        # 旧ファイルがあるときは、新規承認や上書きで置き換えない。
        if not has_lock and (legacy_lock.exists() or legacy_lock.is_symlink()):
            raise StageError("LOCAL_POC_IMAGE_LOCK_MIGRATION_REQUIRED")
        code, git_head, _ = call(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD^{commit}"],
            {
                key: value
                for key, value in self.environment.items()
                if not key.startswith("GIT_")
            },
        )
        git_head = git_head.strip()
        insist(
            code == 0 and re.fullmatch(r"[0-9a-f]{40}", git_head),
            "LOCAL_POC_GIT_HEAD_UNAVAILABLE",
        )
        insist(
            all(
                self.values[key].endswith(":main-" + git_head[:12])
                for key in IMAGE_KEYS
            ),
            "LOCAL_POC_HEAD_MISMATCH",
        )
        self.local_poc_images = self.inspect_local_poc()
        approval = {
            "mode": "local-poc",
            "head": git_head,
            "site": env_file.name,
            "images": self.local_poc_images,
        }
        if has_lock or not plan:
            insist(image_lock.is_file(), "LOCAL_POC_IMAGE_LOCK_REQUIRED")
            private_file(
                image_lock, "LOCAL_POC_IMAGE_LOCK_REQUIRED", mode=0o600
            )
            with os.fdopen(
                os.open(
                    image_lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                ),
                "rb",
            ) as stream:
                info = os.fstat(stream.fileno())
                insist(
                    stat.S_ISREG(info.st_mode)
                    and stat.S_IMODE(info.st_mode) == 0o600
                    and info.st_uid == os.getuid()
                    and info.st_nlink == 1,
                    "LOCAL_POC_IMAGE_LOCK_REQUIRED",
                )
                raw = stream.read(4097)
            insist(
                len(raw) <= 4096
                and json.loads(raw, object_pairs_hook=unique_json) == approval,
                "LOCAL_POC_IMAGE_LOCK_MISMATCH",
            )
        if plan:
            local_images.verify_connect(
                self.local_poc_call,
                self.local_poc_images["CONNECT_IMAGE"],
                java_safe,
                self.local_poc_plugin_tree,
            )
            insist(
                self.inspect_local_poc() == self.local_poc_images,
                "LOCAL_POC_IMAGE_CHANGED",
            )
            if not has_lock:
                output_state(image_lock, approval)

    def inspect_local_poc(self):
        """定義済みのタグを実際のローカルイメージIDに解決する。"""
        return {
            key: local_images.identify(self.local_poc_call, self.values[key])
            for key in IMAGE_KEYS
        }

    def preflight_local(self):
        """OCIでconfigと結び付けたmanifestだけを起動前に許す。"""
        for key, expected in self.images.items():
            insist(expected is not None, "APPROVED_OCI_RECEIPT_REQUIRED")
            code, raw, _ = call(
                inspect_command(self.values[key]), self.environment
            )
            insist(code == 0, "LOADED_OCI_IMAGE_MISMATCH")
            try:
                verify_engine_inspection(raw, expected["manifest"])
            except (ImageError, ValueError) as error:
                raise StageError("LOADED_OCI_IMAGE_MISMATCH") from error

    def container(self, service, key, networks):
        """画像ID、稼動状態、所有ラベルと意図せぬ公開を全て検証する。"""
        code, found, _ = call(
            [*self.compose, "ps", "-q", service], self.environment
        )
        ident = found.strip()
        insist(
            code == 0 and re.fullmatch(r"[0-9a-f]{64}", ident),
            "OWNED_CONTAINER_REQUIRED",
        )
        fields = (
            ".State.Running",
            '.Config.Labels "com.docker.compose.project"',
            '.Config.Labels "com.docker.compose.service"',
            ".Config.Image",
            ".Image",
            ".ImageManifestDescriptor",
            ".HostConfig.PortBindings",
            ".NetworkSettings.Networks",
            ".HostConfig.Privileged",
            ".Mounts",
        )
        templates = [
            "{{json (index " + item + ")}}"
            if " " in item
            else "{{json " + item + "}}"
            for item in fields
        ]
        code, data, _ = call(
            [
                *self.docker,
                "inspect",
                "--type",
                "container",
                "--format",
                "\n".join(templates),
                ident,
            ],
            self.environment,
        )
        insist(code == 0, "CONTAINER_INSPECTION_FAILED")
        parsed = [json.loads(item) for item in data.splitlines()]
        insist(len(parsed) == len(fields), "CONTAINER_INSPECTION_FAILED")
        (
            running,
            project,
            label,
            image,
            image_id,
            image_manifest,
            ports,
            joined,
            privileged,
            mounts,
        ) = parsed
        expected_image = (
            self.local_poc_images[key] if self.local_poc else self.values[key]
        )
        insist(
            running
            and project == self.namespace.compose_project
            and label == service
            and image == expected_image
            and not ports
            and privileged is False
            and isinstance(joined, dict)
            and set(joined)
            == {
                self.namespace.resource_prefix + "_" + item
                for item in networks
            },
            "CONTAINER_BOUNDARY_MISMATCH",
        )
        check_mounts(
            service,
            mounts,
            self.values,
            resource_prefix=self.namespace.resource_prefix,
            namespace=self.namespace,
        )
        local = self.images[key]
        if self.local_poc:
            insist(
                image_id == self.local_poc_images[key],
                "RUNNING_LOCAL_POC_IMAGE_MISMATCH",
            )
        elif local:
            # Docker .Image can denote a stored target, not the platform
            # manifest and never the OCI config digest for this engine.
            try:
                require_manifest_descriptor(
                    image_manifest, local["manifest"], platform_required=True
                )
            except (ImageError, ValueError) as error:
                raise StageError("RUNNING_LOCAL_MANIFEST_MISMATCH") from error
        else:
            code, digests, _ = call(
                [
                    *self.docker,
                    "image",
                    "inspect",
                    "--format",
                    "{{json .RepoDigests}}",
                    image_id,
                ],
                self.environment,
            )
            pinned = image.split("@")[1]
            repository = image.split("@")[0]
            if ":" in repository.rsplit("/", 1)[-1]:
                repository = repository.rsplit(":", 1)[0]
            insist(
                code == 0 and repository + "@" + pinned in json.loads(digests),
                "RUNNING_IMAGE_DIGEST_MISMATCH",
            )
        if self.local_poc:
            insist(
                self.local_poc_containers.setdefault(service, ident) == ident,
                "LOCAL_POC_CONTAINER_REPLACED",
            )
        if self.managed_namespace:
            self.verify_namespace_settings(service, ident)
            self.verify_namespace_resources(service, networks)
            insist(
                self.namespace_containers.setdefault(service, ident) == ident,
                "CDC_NAMESPACE_CONTAINER_REPLACED",
            )
        code, uid, _ = self.execute(service, ["id", "-u"])
        insist(
            code == 0
            and re.fullmatch(r"[1-9][0-9]*", uid.strip())
            and (service != CONNECT or uid.strip() == "1001"),
            "RUNTIME_UID_MISMATCH",
        )
        code, output, errors = self.execute(service, ["java", "-version"])
        insist(code == 0 and java_safe(output + errors), "UNPATCHED_JVM")
        return ident

    def check_private_sql(self, ident):
        """従来の内容検査を照合したConnectのUID 1001だけで実行する。"""
        mode = "poc" if trust_server_certificate(self.values) else "verified"
        code, output, _ = call(
            [
                *self.docker,
                "exec",
                "-i",
                ident,
                "/bin/sh",
                "-s",
                "--",
                mode,
                self.namespace.sql_properties,
                self.namespace.truststore,
            ],
            self.environment,
            data=SQL_INPUT_PROBE.read_text(encoding="utf-8"),
        )
        labels = {
            21: "PRIVATE_SQL_PROPERTIES_INVALID",
            22: "PRIVATE_TRUSTSTORE_PASSWORD_UNSUPPORTED",
            23: "PRIVATE_TRUSTSTORE_INVALID",
            24: "PRIVATE_SQL_CONTAINER_VALIDATOR_UNAVAILABLE",
        }
        insist(
            code == 0 and not output,
            labels.get(code, "PRIVATE_SQL_CONTAINER_VALIDATION_FAILED"),
        )

    def execute(self, service, program, data=None, *, raw=False):
        """コマンド文字列のシェル評価なしで専用サービス内だけ実行する。"""
        if self.local_poc:
            ident = self.local_poc_containers.get(service)
            insist(ident is not None, "LOCAL_POC_CONTAINER_NOT_VERIFIED")
            interactive = ["-i"] if data is not None else []
            command = [*self.docker, "exec", *interactive, ident, *program]
        elif self.managed_namespace:
            ident = self.namespace_containers.get(service)
            insist(ident is not None, "CDC_NAMESPACE_CONTAINER_NOT_VERIFIED")
            interactive = ["-i"] if data is not None else []
            command = [*self.docker, "exec", *interactive, ident, *program]
        else:
            command = [*self.compose, "exec", "-T", service, *program]
        return call(
            command,
            self.environment,
            data=data,
            raw=raw,
        )

    def verify_namespace_resources(self, service, networks):
        """名前だけでなく、Composeの資源所有ラベルを照合する。"""
        resource = self.namespace.resource_prefix
        volumes = (
            ("connect_data", "connect_logs", "connect_config")
            if service == CONNECT
            else ("broker_log", "broker_secrets", "broker_config")
        )
        for kind, keys in (("volume", volumes), ("network", sorted(networks))):
            label = "com.docker.compose." + kind
            template = (
                '{{json (index .Labels "com.docker.compose.project")}}'
                + "\n"
                + "{{json (index .Labels "
                + json.dumps(label)
                + ")}}"
            )
            for key in keys:
                code, payload, _ = call(
                    [
                        *self.docker,
                        kind,
                        "inspect",
                        "--format",
                        template,
                        f"{resource}_{key}",
                    ],
                    self.environment,
                )
                expected = [self.namespace.compose_project, key]
                insist(
                    code == 0
                    and [json.loads(line) for line in payload.splitlines()]
                    == expected,
                    "CDC_NAMESPACE_RESOURCE_OWNERSHIP_MISMATCH",
                )

    def verify_namespace_settings(self, service, ident):
        """比較結果だけをDockerから取得し、環境変数の値を返さない。"""
        names = self.namespace
        if service == CONNECT:
            expected = {
                "GROUP_ID": names.connect_group,
                "CONFIG_STORAGE_TOPIC": names.config_topic,
                "OFFSET_STORAGE_TOPIC": names.offset_topic,
                "STATUS_STORAGE_TOPIC": names.status_topic,
                "BOOTSTRAP_SERVERS": self.bootstrap,
                "CONNECT_LISTENERS": names.connect_listener,
                "CONNECT_TOPIC_CREATION_ENABLE": self.values.get(
                    AUTO_TOPIC_KEY, "false"
                ),
            }
            provider = "CONNECT_CONFIG_PROVIDERS_FILE_PARAM_ALLOWED_PATHS"
            expected[provider] = names.secret_directory
        else:
            insist(service == BROKER, "CDC_NAMESPACE_SERVICE_INVALID")
            expected = {
                "KAFKA_ADVERTISED_LISTENERS": "BROKER://" + self.bootstrap,
                "KAFKA_CONTROLLER_QUORUM_VOTERS": names.quorum_voter,
                "KAFKA_NODE_ID": str(names.node_id),
                "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
                "KAFKA_DELETE_TOPIC_ENABLE": "false",
            }
        kind = "connect" if service == CONNECT else "broker"
        heap_min = getattr(names, kind + "_heap_min_mib")
        heap_max = getattr(names, kind + "_heap_max_mib")
        expected["KAFKA_HEAP_OPTS"] = f"-Xms{heap_min}m -Xmx{heap_max}m"
        template = ""
        for key, value in expected.items():
            prefix = key + "="
            test = json.dumps(f"%.{len(prefix)}s")
            full = json.dumps(prefix + value)
            template += (
                "{{range .Config.Env}}{{if eq (printf "
                + test
                + " .) "
                + json.dumps(prefix)
                + "}}{{if eq . "
                + full
                + "}}Y{{else}}N{{end}}{{end}}{{end}}|"
            )
        code, result, _ = call(
            [*self.docker, "inspect", "--format", template, ident],
            self.environment,
        )
        insist(
            code == 0 and result.strip() == "Y|" * len(expected),
            "CDC_NAMESPACE_EFFECTIVE_SETTINGS_MISMATCH",
        )

        # Dockerの実効値を確認し、Compose展開後の上書きも拒否する。
        limits = (
            "{{.HostConfig.NanoCpus}}\n{{.HostConfig.Memory}}\n"
            '{{index .HostConfig.LogConfig.Config "max-size"}}\n'
            '{{index .HostConfig.LogConfig.Config "max-file"}}'
        )
        code, result, _ = call(
            [*self.docker, "inspect", "--format", limits, ident],
            self.environment,
        )
        actual = result.splitlines()
        cpu = getattr(names, kind + "_cpu_millis") * 1_000_000
        # Composeの浮動小数点変換差は、設定単位の半ミリCPU未満に限り許容する。
        insist(
            code == 0
            and bool(actual)
            and re.fullmatch(r"[0-9]{1,19}", actual[0])
            and abs(int(actual[0]) - cpu) < 500_000
            and actual[1:]
            == [
                str(getattr(names, kind + "_memory_mib") * 1024**2),
                f"{names.log_size_mib}m",
                str(names.log_files),
            ],
            "CDC_NAMESPACE_EFFECTIVE_LIMITS_MISMATCH",
        )

    def verify_topic_creation_mode(self, service, ident):
        """設定が実コンテナへ反映済みか、許可キーだけを検査する。"""
        if not insists_auto_topic_setting(self.values):
            return
        expected = (
            "CONNECT_TOPIC_CREATION_ENABLE=true"
            if service == CONNECT
            else "KAFKA_AUTO_CREATE_TOPICS_ENABLE=false"
        )
        opposite = (
            expected.replace("=true", "=false")
            if service == CONNECT
            else ("KAFKA_AUTO_CREATE_TOPICS_ENABLE=true")
        )
        template = (
            "{{range .Config.Env}}{{if eq . "
            + json.dumps(expected)
            + "}}Y{{end}}{{if eq . "
            + json.dumps(opposite)
            + "}}N{{end}}{{end}}"
        )
        code, result, _ = call(
            [*self.docker, "inspect", "--format", template, ident],
            self.environment,
        )
        insist(code == 0 and result.strip() == "Y", "CDC_TOPIC_MODE_MISMATCH")

    def broker(self, command, arguments, *, raw=False):
        """専用KRaftアドレスに固定された管理クライアント。"""
        return self.execute(
            BROKER,
            [
                "/opt/kafka/bin/kafka-" + command + ".sh",
                "--bootstrap-server",
                self.bootstrap,
                *arguments,
            ],
            raw=raw,
        )

    def http(self, path, *, post=None, put=None):
        """ループバックだけを使い、RESTの応答やエラー本文を公開しない。"""
        params = [
            "curl",
            "-q",
            "--noproxy",
            "*",
            "-sS",
            "--connect-timeout",
            "2",
            "--max-time",
            "10",
            "-w",
            "\n%{http_code}",
            self.namespace.connect_listener + path,
        ]
        data = None
        if put is not None:
            insist(
                post is None
                and path
                == "/connectors/" + self.namespace.connector_name + "/config",
                "CONNECTOR_UNEXPECTED_WRITE",
            )
        if post is not None or put is not None:
            params += [
                "-X",
                "POST" if put is None else "PUT",
                "-H",
                "Content-Type: application/json",
                "--data-binary",
                "@-",
            ]
            data = json.dumps(post if put is None else put)
        code, output, _ = self.execute(CONNECT, params, data)
        if code != 0:
            return 0, None
        body, separator, status = output.rpartition("\n")
        insist(separator and status.isdecimal(), "CONNECT_HTTP_INVALID")
        if status in {"200", "201"}:
            return int(status), json.loads(body, object_pairs_hook=unique_json)
        return int(status), None


def check_mounts(
    service,
    mounts,
    values,
    *,
    resource_prefix=RESOURCE_PREFIX,
    namespace=LEGACY_NAMESPACE,
):
    """専用ボリュームと、許可した読取専用2ファイルだけを照合する。"""
    if service == BROKER:
        expected = {
            name: ("volume", resource_prefix + "_" + label, True)
            for name, label in (
                ("/var/lib/kafka/data", "broker_log"),
                ("/etc/kafka/secrets", "broker_secrets"),
                ("/mnt/shared/config", "broker_config"),
            )
        }
    else:
        expected = {
            "/kafka/" + kind: (
                "volume",
                resource_prefix + "_connect_" + kind,
                True,
            )
            for kind in ("data", "logs", "config")
        }
        expected[namespace.sql_properties] = (
            "bind",
            values["SQL_PROPERTIES_FILE"],
            False,
        )
        if not trust_server_certificate(values):
            expected[namespace.truststore] = (
                "bind",
                values["TRUSTSTORE_FILE"],
                False,
            )
    actual = {
        mount["Destination"]: (
            mount["Type"],
            mount.get("Source")
            if mount["Type"] == "bind"
            else mount.get("Name"),
            mount["RW"],
        )
        for mount in mounts
    }
    insist(
        len(mounts) == len(actual) and actual == expected,
        "CONTAINER_MOUNTS_MISMATCH",
    )


def unique_json(items):
    """曖昧なREST応答を読み戻し成功と扱わない。"""
    result = dict(items)
    insist(len(result) == len(items), "DUPLICATE_REST_KEY")
    return result


def broker_ready(runtime):
    """稼動中のKRaftクォーラムと期待した専用クラスタIDを確認する。"""
    code, output, _ = runtime.broker(
        "metadata-quorum", ["describe", "--status"]
    )
    if code != 0:
        return False
    cluster = re.findall(r"^ClusterId:\s*(\S+)\s*$", output, re.MULTILINE)
    leader = re.findall(r"^LeaderId:\s*(\d+)\s*$", output, re.MULTILINE)
    insist(cluster == [runtime.values["CLUSTER_ID"]], "WRONG_KRAFT_CLUSTER")
    return leader == [str(active_namespace(runtime).node_id)]


def list_topics(runtime, targets):
    """想定外のtopicが一つでもあれば先に中止する。"""
    code, output, _ = runtime.broker("topics", ["--list"])
    insist(code == 0, "TOPIC_LIST_FAILED")
    known = {line for line in output.splitlines() if line}
    insist(known <= targets.keys() | BROKER_NATIVE, "FOREIGN_TOPIC")
    return known


def check_topic(runtime, name, policy):
    """正準の単一partitionとISR、実効保持とcleanup設定を確認する。"""
    code, output, _ = runtime.broker("topics", ["--describe", "--topic", name])
    insist(code == 0, "TOPIC_DESCRIBE_FAILED")
    escaped = re.escape(name)
    node_id = str(active_namespace(runtime).node_id)
    summaries = [
        line
        for line in output.splitlines()
        if re.search(r"\bTopic:\s+" + escaped + r"(?:\s|$)", line)
    ]
    insist(
        len(summaries) == 2
        and re.search(r"\bPartitionCount:\s+1(?:\s|$)", summaries[0])
        and re.search(r"\bReplicationFactor:\s+1(?:\s|$)", summaries[0])
        and all(
            re.search(
                r"\b" + key + r":\s+" + value + r"(?:\s|$)", summaries[1]
            )
            for key, value in (
                ("Partition", "0"),
                ("Leader", node_id),
                ("Replicas", node_id),
                ("Isr", node_id),
            )
        ),
        "TOPIC_PARTITION_OR_ISR_MISMATCH",
    )
    code, output, _ = runtime.broker(
        "configs",
        [
            "--describe",
            "--entity-type",
            "topics",
            "--entity-name",
            name,
            "--all",
        ],
    )
    insist(code == 0, "TOPIC_SETTINGS_UNREADABLE")
    for setting, expected in policy.items():
        matches = re.findall(
            r"^\s*" + re.escape(setting) + r"=([^\s]+)(?:\s|$)",
            output,
            re.MULTILINE,
        )
        insist(matches == [expected], "TOPIC_SETTINGS_MISMATCH")


def topics(runtime, *, create):
    """未作成分だけ作成し、全契約を読んでから次工程を許す。"""
    runtime.container(BROKER, "KAFKA_IMAGE", {"broker"})
    wait_until(lambda: broker_ready(runtime), "BROKER_NOT_READY")
    targets = topic_contract(runtime.values["SQL_DATABASE"])
    before = list_topics(runtime, targets)
    # 稼働履歴のあるクラスタで失ったログを初期状態に置き換えない。
    if not targets.keys() <= before:
        if before or not create:
            refuse_incomplete_topics(
                targets, before, PREFIX, initialize=create
            )
    for name, policy in targets.items():
        if name in before:
            check_topic(runtime, name, policy)
    for name, policy in targets.items():
        if name not in before:
            insist(create, "TOPIC_MISSING")
            code, _, _ = runtime.broker(
                "topics",
                [
                    "--create",
                    "--if-not-exists",
                    "--topic",
                    name,
                    "--partitions",
                    "1",
                    "--replication-factor",
                    "1",
                    *(
                        item
                        for key, val in policy.items()
                        for item in ("--config", f"{key}={val}")
                    ),
                ],
            )
            insist(code == 0, "TOPIC_CREATE_FAILED")
            check_topic(runtime, name, policy)
    after = list_topics(runtime, targets)
    insist(after - BROKER_NATIVE == targets.keys(), "TOPIC_MISSING")
    data_topics = {name for name in after if name.startswith(PREFIX + ".")}
    insist(
        data_topics == sequence_map(runtime.values["SQL_DATABASE"]).keys(),
        "CONSUMER_TOPIC_MAP_MISMATCH",
    )


def connect_ready(runtime):
    """Connect実体とSQL Server plugin版、接続先Kafkaクラスタを照合する。"""
    status, version = runtime.http("/")
    if status in {0, 503}:
        return False
    insist(
        status == 200
        and isinstance(version, dict)
        and version.get("version") == "4.3.1"
        and version.get("kafka_cluster_id") == runtime.values["CLUSTER_ID"],
        "CONNECT_RUNTIME_MISMATCH",
    )
    status, plugins = runtime.http("/connector-plugins")
    insist(status == 200 and isinstance(plugins, list), "PLUGIN_LIST_FAILED")
    selected = [
        item
        for item in plugins
        if isinstance(item, dict) and item.get("class") == CONNECTOR_CLASS
    ]
    insist(
        len(selected) == 1
        and selected[0].get("version") == "3.7.1.Final"
        and selected[0].get("type") == "source",
        "SQLSERVER_PLUGIN_MISMATCH",
    )
    if getattr(runtime, "local_poc", False) is True:
        insist(
            not any(
                isinstance(item, dict)
                and re.search(
                    r"oracle|apicurio", str(item.get("class", "")), re.I
                )
                for item in plugins
            ),
            "LOCAL_POC_FORBIDDEN_PLUGIN",
        )
    return True


def active_namespace(runtime):
    """実行設定を正本にし、旧プロファイルの合成試験では既定を使う。"""
    resolved = getattr(runtime, "namespace", None)
    return (
        resolved if isinstance(resolved, NamespaceConfig) else LEGACY_NAMESPACE
    )


def require_own_connector(runtime):
    """専用workerに他のコネクターがあれば接続しない。"""
    status, found = runtime.http("/connectors")
    insist(
        status == 200
        and found in ([], [active_namespace(runtime).connector_name]),
        "FOREIGN_OR_UNREADABLE_CONNECTOR",
    )
    return found == [active_namespace(runtime).connector_name]


def registered_config(runtime, expected, *, ordered=True):
    """Kafkaに保管された設定を秘密参照を含め完全一致で確認する。"""
    if not require_own_connector(runtime):
        return False
    status, config = runtime.http(
        "/connectors/" + active_namespace(runtime).connector_name + "/config"
    )
    insist(status == 200 and type(config) is dict, "CONNECTOR_CONFIG_DRIFT")
    same = config == expected
    if not ordered and not same:
        summary = summarize_connector_delta(config, expected)
        same = (
            summary["table_selection"] == "same"
            and not summary["other_connector_settings_differ"]
        )
    insist(same, "CONNECTOR_CONFIG_DRIFT")
    return True


def connector_ready(runtime):
    """RUNNINGのsourceタスクがちょうど一つであることを確認する。"""
    status, data = runtime.http(
        "/connectors/" + active_namespace(runtime).connector_name + "/status"
    )
    if status in {0, 404, 409, 503}:
        return False
    insist(
        status == 200
        and isinstance(data, dict)
        and data.get("name") == active_namespace(runtime).connector_name
        and data.get("type") == "source"
        and isinstance(data.get("connector"), dict)
        and isinstance(data.get("tasks"), list),
        "CONNECTOR_STATUS_INVALID",
    )
    tasks = data["tasks"]
    insist(
        all(isinstance(task, dict) for task in tasks),
        "CONNECTOR_STATUS_INVALID",
    )
    states = [data["connector"].get("state"), *(t.get("state") for t in tasks)]
    insist(
        all(
            state in {"RUNNING", "RESTARTING", "UNASSIGNED"}
            for state in states
        ),
        "CONNECTOR_OR_TASK_UNHEALTHY",
    )
    return states == ["RUNNING", "RUNNING"] and tasks[0].get("id") == 0


def register(runtime, *, create, selection=None, discover_schema=False):
    """未登録時のPOSTだけを許し、競合時も読み戻して判定する。"""
    observed = None
    if selection is None:
        topics(runtime, create=False)
    else:
        observed = ensure_selected_topics(runtime, selection, initialize=False)
    ident = runtime.container(
        CONNECT, "CONNECT_IMAGE", {"broker", "sql_egress"}
    )
    runtime.check_private_sql(ident)
    if selection is not None and insists_auto_topic_setting(runtime.values):
        runtime.verify_topic_creation_mode(CONNECT, ident)
    wait_until(lambda: connect_ready(runtime), "CONNECT_NOT_READY")
    expected = connector_contract(
        runtime.values,
        selection,
        discover_schema=discover_schema,
        namespace=active_namespace(runtime),
    )
    if not registered_config(runtime, expected, ordered=selection is None):
        insist(create, "CONNECTOR_MISSING")
        status, _ = runtime.http(
            "/connectors",
            post={
                "name": active_namespace(runtime).connector_name,
                "config": expected,
            },
        )
        insist(status in {201, 409}, "CONNECTOR_CREATE_FAILED")
        insist(
            registered_config(runtime, expected, ordered=selection is None),
            "CONNECTOR_MISSING",
        )
    wait_until(lambda: connector_ready(runtime), "CONNECTOR_NOT_READY")
    insist(
        registered_config(runtime, expected, ordered=selection is None),
        "CONNECTOR_MISSING",
    )
    return observed


def proof_topics(values, selection=None, namespace=LEGACY_NAMESPACE):
    """厳密な復旧照合では選択した全topic IDを引き続き必要とする。"""
    if selection is None:
        return tuple(topic_contract(values["SQL_DATABASE"]))
    layout = configured_topic_layout(selection, namespace)
    return (*layout.infrastructure, *layout.data)


def state_namespace_binding(selection, namespace):
    """名前変更や別の表集合に古い証跡を使わない。"""
    if namespace.sha256 is None:
        return {}
    insist(selection is not None, "CDC_STATE_TABLE_SELECTION_REQUIRED")
    shape = json.dumps(
        [selection.database, *selection.enabled_tables],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return {
        "version": 2,
        "effective_namespace_sha256": namespace.effective_sha256,
        "table_selection_sha256": hashlib.sha256(shape).hexdigest(),
    }


def validate_state(data, values, selection=None, namespace=LEGACY_NAMESPACE):
    """状態証跡の宛先・全topic ID・LSN・履歴終端が不足なら拒否する。"""
    binding = state_namespace_binding(selection, namespace)
    common = {"cluster", "topics", "commit_lsn", "history_end", "broker_state"}
    insist(
        type(data) is dict
        and set(data) == common.union(binding)
        and all(data[key] == val for key, val in binding.items())
        and data["cluster"] == values["CLUSTER_ID"]
        and type(data["topics"]) is dict
        and data["topics"].keys()
        == set(proof_topics(values, selection, namespace))
        and all(
            type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{22}", value)
            for value in data["topics"].values()
        )
        and len(set(data["topics"].values())) == len(data["topics"])
        and type(data["commit_lsn"]) is str
        and re.fullmatch(
            r"[0-9a-f]{8}:[0-9a-f]{8}:[0-9a-f]{4}", data["commit_lsn"]
        )
        and int(data["commit_lsn"].replace(":", ""), 16) > 0
        and type(data["history_end"]) is int
        and data["history_end"] > 0
        and valid_broker_proof(data["broker_state"])
        and data["broker_state"]["history"]["high"] == data["history_end"],
        "CONTINUITY_RECEIPT_INVALID",
    )
    return data


def broker_state(runtime, selection=None, *, allow_pending=False):
    """Connectを起動せず、brokerだけで状態実体の指紋を確認できる。"""
    identities = selected_topic_ids(
        runtime,
        proof_topics(runtime.values, selection, active_namespace(runtime)),
    )
    evidence = {}
    for name, topic in (
        ("history", active_namespace(runtime).history_topic),
        ("offset", active_namespace(runtime).offset_topic),
    ):
        code, output, _ = runtime.broker(
            "get-offsets", ["--topic", topic, "--time", "latest"]
        )
        high = re.fullmatch(re.escape(topic) + r":0:([0-9]+)\s*", output)
        insist(code == 0 and high, "DURABLE_TOPIC_END_UNVERIFIED")
        count = int(high[1])
        if count == 0 and allow_pending:
            raise BootstrapStatePending("DURABLE_TOPIC_STATE_PENDING")
        insist(
            count > 0 and (name != "history" or count <= LIMIT),
            "DURABLE_TOPIC_STATE_EMPTY_OR_EXCEEDS_CDC_INFRA_LIMIT",
        )
        first = 0 if name == "history" else count - 1
        rows = count if name == "history" else 1
        code, payload, _ = runtime.broker(
            "console-consumer", read_arguments(topic, first, rows), raw=True
        )
        insist(code == 0, "DURABLE_TOPIC_CONTENT_UNVERIFIED")
        try:
            digest = framed_digest(payload, first=first, count=rows, kind=name)
        except RecordProofError as error:
            raise StageError(str(error)) from None
        evidence[name] = {"high": count, "sha256": digest}
    return identities, evidence


def valid_broker_proof(proof):
    """証跡の記録形式、件数とハッシュだけを受け入れる。"""
    return (
        type(proof) is dict
        and set(proof) == {"offset", "history"}
        and all(
            type(entry) is dict
            and set(entry) == {"high", "sha256"}
            and type(entry["high"]) is int
            and entry["high"] > 0
            and isinstance(entry["sha256"], str)
            and re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
            for entry in proof.values()
        )
        and proof["history"]["high"] <= 64
    )


def require_safe_broker_restore(runtime, saved, selection=None):
    """他のworkerや履歴が動き出す前に、exact復旧点を読取照合する。"""
    code, output, _ = call(
        [*runtime.compose, "ps", "-q", CONNECT], runtime.environment
    )
    insist(code == 0 and not output.strip(), "CONNECT_MUST_NOT_BE_RUNNING")
    if selection is None:
        topics(runtime, create=False)
    else:
        ensure_selected_topics(runtime, selection, initialize=False)
    ids, current = broker_state(runtime, selection)
    insist(saved["topics"] == ids, "TOPIC_GENERATION_MISMATCH")
    insist(saved["broker_state"] == current, "BROKER_ARCHIVED_STATE_MISMATCH")


def runtime_state(runtime, selection=None, *, allow_pending=False):
    """起動後には別途RESTで確定SQL位置とソースpartitionを確認する。"""
    values = runtime.values
    identities, durable = broker_state(
        runtime, selection, allow_pending=allow_pending
    )
    code, content = runtime.http(
        "/connectors/" + active_namespace(runtime).connector_name + "/offsets"
    )
    insist(code == 200 and type(content) is dict, "OFFSET_STATE_UNVERIFIED")
    offsets = content.get("offsets")
    if allow_pending and type(offsets) is list and not offsets:
        raise BootstrapStatePending("OFFSET_STATE_PENDING")
    insist(
        type(offsets) is list and len(offsets) == 1, "OFFSET_STATE_UNVERIFIED"
    )
    expected_partition = {
        "server": active_namespace(runtime).data_prefix,
        "database": values["SQL_DATABASE"],
    }
    item = offsets[0]
    insist(
        type(item) is dict
        and item.get("partition") == expected_partition
        and type(item.get("offset")) is dict,
        "OFFSET_STATE_UNVERIFIED",
    )
    commit = item["offset"].get("commit_lsn")
    snapshot = item["offset"].get("snapshot")
    if allow_pending and (
        (snapshot is True and (commit is None or type(commit) is str))
        or (snapshot in (None, False) and commit is None)
    ):
        raise BootstrapStatePending("OFFSET_STATE_PENDING")
    insist(
        type(commit) is str and not snapshot,
        "OFFSET_STATE_UNVERIFIED",
    )
    return validate_state(
        {
            **state_namespace_binding(selection, active_namespace(runtime)),
            "cluster": values["CLUSTER_ID"],
            "topics": identities,
            "commit_lsn": commit.lower(),
            "history_end": durable["history"]["high"],
            "broker_state": durable,
        },
        values,
        selection,
        active_namespace(runtime),
    )


def compare_state(baseline, current):
    """同名作り直し、未確定、履歴・LSN巻き戻しを成功にしない。"""
    insist(
        baseline["topics"] == current["topics"], "TOPIC_GENERATION_MISMATCH"
    )
    insist(
        current["commit_lsn"] >= baseline["commit_lsn"]
        and current["history_end"] >= baseline["history_end"],
        "CDC_STATE_REGRESSED",
    )


def output_state(path, document, *, max_bytes=None):
    """既存receiptを上書きせず、所有者だけの記録を新規作成する。"""
    path = path.absolute()
    insist(path.parent.resolve() == path.parent, "PRIVATE_STATE_PATH_REQUIRED")
    body = json.dumps(document, indent=2) + "\n"
    insist(
        max_bytes is None or len(body.encode("utf-8")) <= max_bytes,
        "STATE_RECEIPT_TOO_LARGE",
    )
    with os.fdopen(
        os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        ),
        "w",
    ) as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def configured_topic_layout(selection, namespace=LEGACY_NAMESPACE):
    """Kafka 側の四役をデータトピックとは別に解決する。"""
    return topic_layout(
        infrastructure=namespace.infrastructure_topics,
        prefix=namespace.data_prefix,
        database=selection.database,
        enabled_tables=selection.enabled_tables,
    )


def describe_selected_topics(runtime):
    """読み取れなかった一覧を空クラスタと混同しない。"""
    code, output, _ = runtime.broker("topics", ["--list"])
    insist(code == 0, "TOPIC_LIST_FAILED")
    # Kafkaは0件でも空文字をprintlnするので、成功した空行はtopicではない。
    # 非空の行を勝手に捨てず、想定外の出力は初期化前に停止する。
    output = output.replace("\r\n", "\n")
    if output in {"", "\n"}:
        return set()
    names = output.removesuffix("\n").split("\n")
    insist(
        len(names) == len(set(names))
        and all(
            re.fullmatch(r"[A-Za-z0-9._-]{1,249}", name)
            and name not in {".", ".."}
            for name in names
        ),
        "TOPIC_LIST_INVALID",
    )
    return set(names)


def data_topic_policy(namespace):
    """データの保持期間だけを名前空間の設定に従って変える。"""
    return CDC_SETTINGS | {
        "retention.ms": str(namespace.data_retention_ms),
        "retention.bytes": str(namespace.data_retention_bytes),
    }


def selected_topic_policies(layout, namespace=LEGACY_NAMESPACE):
    """現行の基盤契約を維持し、選択されたデータ用を分ける。"""
    foundation = {
        name: HISTORY_SETTINGS if name == layout.history else COMPACT
        for name in layout.infrastructure
    }
    return foundation, {
        name: data_topic_policy(namespace) for name in layout.data
    }


def ensure_selected_topics(runtime, selection, *, initialize):
    """専用クラスタで同名の既存資源を検査し、不足分だけを作る。"""
    layout = configured_topic_layout(selection, active_namespace(runtime))
    foundation, data = selected_topic_policies(
        layout, active_namespace(runtime)
    )
    policy = foundation | data
    auto = insists_auto_topic_setting(runtime.values)
    ident = runtime.container(BROKER, "KAFKA_IMAGE", {"broker"})
    if auto:
        runtime.verify_topic_creation_mode(BROKER, ident)
    wait_until(lambda: broker_ready(runtime), "BROKER_NOT_READY")
    before = describe_selected_topics(runtime)
    missing_foundation = foundation.keys() - before
    if missing_foundation:
        # 一部の内部ログが失われた基盤は、初期化で修復しない。
        # 旧データの世代を新しい内部ログで上書きすることも拒否する。
        prefix = active_namespace(runtime).data_prefix
        if (
            missing_foundation != foundation.keys()
            or before - BROKER_NATIVE
            or not initialize
        ):
            refuse_incomplete_topics(
                policy, before, prefix, initialize=initialize
            )
    for name, settings in policy.items():
        if name in before:
            check_topic(runtime, name, settings)
    required = foundation.keys() if auto else policy.keys()
    missing = required - before
    insist(not missing or initialize, "TOPIC_MISSING")
    previous_ids = {}
    if missing and not missing_foundation:
        previous_ids = existing_selection_ids(runtime, selection, before)
    for name, settings in policy.items():
        if name not in missing:
            continue
        code, _, _ = runtime.broker(
            "topics",
            [
                "--create",
                "--if-not-exists",
                "--topic",
                name,
                "--partitions",
                "1",
                "--replication-factor",
                "1",
                *(
                    value
                    for key, val in settings.items()
                    for value in ("--config", f"{key}={val}")
                ),
            ],
        )
        insist(code == 0, "TOPIC_CREATE_FAILED")
        check_topic(runtime, name, settings)
    after = describe_selected_topics(runtime)
    insist(required <= after, "TOPIC_MISSING")
    if previous_ids:
        insist(
            selected_topic_ids(runtime, previous_ids) == previous_ids,
            "TOPIC_GENERATION_MISMATCH",
        )
    return tuple(sorted(after.intersection(layout.data)))


def literal_table_filters(value):
    """検証済みの単純な完全名以外を展開して利用しない。"""
    # このCLIが生成した単純な完全名の集合である場合のみ比較する。
    # 任意の正規表現や資格情報を含み得る外部値は報告しない。
    item = r"[A-Za-z_][A-Za-z0-9_]{0,127}\\\.[A-Za-z_][A-Za-z0-9_]{0,127}"
    pattern = rf"{item}(?:,{item})*"
    if (
        not isinstance(value, str)
        or len(value) > 300_000
        or not re.fullmatch(pattern, value)
    ):
        return None
    filters = value.split(",")
    unique = frozenset(filters)
    return unique if len(filters) == len(unique) else None


def summarize_connector_delta(actual, expected):
    """RESTの生値を出さず、表選択とその他の差分を分ける。"""
    table_key = "table.include.list"
    current = literal_table_filters(actual.get(table_key))
    selected = literal_table_filters(expected[table_key])
    names = {"table_selection": "unverified"}
    if current is not None and selected is not None:
        names = {
            "table_selection": "same" if current == selected else "different",
            "added_table_count": len(selected - current),
            "removed_table_count": len(current - selected),
        }
    return {
        **names,
        "other_connector_settings_differ": (
            {k: v for k, v in actual.items() if k != table_key}
            != {k: v for k, v in expected.items() if k != table_key}
        ),
    }


def existing_selection_ids(runtime, selection, observed):
    """稼働中の表の消失を新しい表の作成と混同しない。"""
    ident = runtime.container(
        CONNECT, "CONNECT_IMAGE", {"broker", "sql_egress"}
    )
    runtime.check_private_sql(ident)
    wait_until(lambda: connect_ready(runtime), "CONNECT_NOT_READY")
    insist(require_own_connector(runtime), "CDC_PREVIOUS_SELECTION_UNVERIFIED")
    status, config = runtime.http(
        "/connectors/" + active_namespace(runtime).connector_name + "/config"
    )
    insist(
        status == 200 and type(config) is dict,
        "CDC_PREVIOUS_SELECTION_UNVERIFIED",
    )
    expected = connector_contract(
        runtime.values,
        selection,
        discover_schema=True,
        namespace=active_namespace(runtime),
    )
    delta = summarize_connector_delta(config, expected)
    insist(
        delta["table_selection"] == "different"
        and delta["added_table_count"] > 0
        and delta["removed_table_count"] == 0
        and not delta["other_connector_settings_differ"],
        "CDC_PREVIOUS_SELECTION_UNVERIFIED",
    )
    current = literal_table_filters(config.get("table.include.list"))
    existing = {
        f"{active_namespace(runtime).data_prefix}.{selection.database}."
        + item.replace(r"\.", ".")
        for item in current
    }
    insist(existing <= observed, "CDC_EXISTING_DATA_TOPIC_MISSING")
    names = (
        *configured_topic_layout(
            selection, active_namespace(runtime)
        ).infrastructure,
        *sorted(existing),
    )
    return selected_topic_ids(runtime, names)


def selected_topic_ids(runtime, names):
    """指定したtopicの論理名ではなくKafkaが返す実体IDを確認する。"""
    identities = {}
    for name in names:
        code, output, _ = runtime.broker(
            "topics", ["--describe", "--topic", name]
        )
        ids = re.findall(
            rf"\bTopic:\s+{re.escape(name)}\s+TopicId:\s+"
            r"([A-Za-z0-9_-]{22})(?:\s|$)",
            output,
        )
        insist(code == 0 and len(ids) == 1, "TOPIC_IDENTITY_UNVERIFIED")
        identities[name] = ids[0]
    insist(
        len(set(identities.values())) == len(identities),
        "TOPIC_IDENTITY_UNVERIFIED",
    )
    return identities


def selected_commit_lsn(runtime, database):
    """登録済みConnectorの確定位置とソースpartitionだけを検査する。"""
    status, evidence = runtime.http(
        "/connectors/" + active_namespace(runtime).connector_name + "/offsets"
    )
    offsets = evidence.get("offsets") if isinstance(evidence, dict) else None
    insist(
        status == 200 and type(offsets) is list and len(offsets) == 1,
        "OFFSET_STATE_UNVERIFIED",
    )
    offset = offsets[0]
    insist(
        type(offset) is dict
        and offset.get("partition")
        == {
            "server": active_namespace(runtime).data_prefix,
            "database": database,
        }
        and type(offset.get("offset")) is dict,
        "OFFSET_STATE_UNVERIFIED",
    )
    position = offset["offset"]
    lsn = position.get("commit_lsn")
    insist(
        isinstance(lsn, str)
        and re.fullmatch(r"[0-9a-fA-F]{8}:[0-9a-fA-F]{8}:[0-9a-fA-F]{4}", lsn)
        and not position.get("snapshot")
        and int(lsn.replace(":", ""), 16) > 0,
        "OFFSET_STATE_UNVERIFIED",
    )
    return lsn.lower()


def history_contains_tables(raw, count, selection):
    """固定版の構造化された履歴を照合し、DDLや列の値は出力しない。"""
    insist(len(raw) <= 4 * 1024 * 1024, "CDC_SCHEMA_HISTORY_SIZE")
    try:
        framed_digest(raw, first=0, count=count, kind="history")
        needed = {
            '"{}"."{}"."{}"'.format(selection.database, row.schema, row.table)
            for row in selection.tables
            if row.enabled
        }
        present = set()
        for entry in raw.split(RECORD.encode())[:-1]:
            value = read_frame_json(entry.split(FIELD.encode())[3])
            if value.get("databaseName") != selection.database:
                continue
            changes = value.get("tableChanges", [])
            insist(type(changes) is list, "CDC_SCHEMA_HISTORY_INVALID")
            for change in changes:
                insist(type(change) is dict, "CDC_SCHEMA_HISTORY_INVALID")
                name = change.get("id")
                operation = change.get("type")
                prior = change.get("previousId")
                if isinstance(prior, str):
                    present.discard(prior)
                if isinstance(name, str) and operation in {"CREATE", "ALTER"}:
                    present.add(name)
                elif isinstance(name, str) and operation == "DROP":
                    present.discard(name)
        return needed <= present
    except RecordProofError:
        raise StageError("CDC_SCHEMA_HISTORY_INVALID") from None


def require_selected_history(runtime, selection, *, prior=None):
    """確定位置から再開する前に対象表の履歴が揃うことを確認する。"""
    topic = active_namespace(runtime).history_topic
    code, output, _ = runtime.broker(
        "get-offsets", ["--topic", topic, "--time", "latest"]
    )
    high = re.fullmatch(re.escape(topic) + r":0:([0-9]+)\s*", output)
    insist(code == 0 and high, "CDC_SCHEMA_HISTORY_UNVERIFIED")
    count = int(high[1])
    insist(1 <= count <= LIMIT, "CDC_SCHEMA_HISTORY_UNVERIFIED")
    code, raw, _ = runtime.broker(
        "console-consumer", read_arguments(topic, 0, count), raw=True
    )
    insist(
        code == 0 and history_contains_tables(raw, count, selection),
        "CDC_SCHEMA_HISTORY_MISSING_TABLE",
    )
    try:
        digest = framed_digest(raw, first=0, count=count, kind="history")
        if prior is not None:
            old_count, old_digest = prior
            insist(count >= old_count, "CDC_STATE_REGRESSED")
            separator = RECORD.encode()
            prefix = separator.join(raw.split(separator)[:old_count])
            insist(
                framed_digest(
                    prefix + separator,
                    first=0,
                    count=old_count,
                    kind="history",
                )
                == old_digest,
                "CDC_SCHEMA_HISTORY_GENERATION_MISMATCH",
            )
    except RecordProofError:
        raise StageError("CDC_SCHEMA_HISTORY_INVALID") from None
    return count, digest


def update_selected_connector(runtime, selection):
    """既存の連続性を確認し、表の純追加だけを一度変更する。"""
    insist(
        not insists_auto_topic_setting(runtime.values),
        "CDC_UPDATE_REQUIRES_PRECREATED_TOPICS",
    )
    expected = connector_contract(
        runtime.values,
        selection,
        discover_schema=True,
        namespace=active_namespace(runtime),
    )
    layout = configured_topic_layout(selection, active_namespace(runtime))
    observed = ensure_selected_topics(runtime, selection, initialize=False)
    ident = runtime.container(
        CONNECT, "CONNECT_IMAGE", {"broker", "sql_egress"}
    )
    runtime.check_private_sql(ident)
    wait_until(lambda: connect_ready(runtime), "CONNECT_NOT_READY")
    insist(require_own_connector(runtime), "CONNECTOR_MISSING")
    endpoint = (
        "/connectors/" + active_namespace(runtime).connector_name + "/config"
    )
    status, actual = runtime.http(endpoint)
    insist(status == 200 and type(actual) is dict, "CONNECT_CONFIG_INVALID")
    delta = summarize_connector_delta(actual, expected)
    insist(
        not delta["other_connector_settings_differ"], "CONNECTOR_CONFIG_DRIFT"
    )
    if delta["table_selection"] != "same":
        insist(
            delta["table_selection"] == "different"
            and delta["added_table_count"] > 0
            and delta["removed_table_count"] == 0,
            "CDC_UPDATE_REQUIRES_ADDITIVE_TABLES",
        )
        names = (*layout.infrastructure, *layout.data)
        identities = selected_topic_ids(runtime, names)
        position = selected_commit_lsn(runtime, selection.database)
        history = require_selected_history(runtime, selection)
        # RESTに条件付きPUTはない。少なくとも既知の並行変更は拒否する。
        status, latest = runtime.http(endpoint)
        insist(
            status == 200 and latest == actual,
            "CDC_UPDATE_CONCURRENT_CONFIG_CHANGE",
        )
        status, _ = runtime.http(endpoint, put=expected)
        insist(status == 200, "CDC_CONNECTOR_UPDATE_RESULT_UNCERTAIN")
        wait_until(lambda: connector_ready(runtime), "CONNECTOR_NOT_READY")
        insist(
            selected_topic_ids(runtime, names) == identities,
            "TOPIC_GENERATION_MISMATCH",
        )
        insist(
            selected_commit_lsn(runtime, selection.database) >= position,
            "CDC_STATE_REGRESSED",
        )
        require_selected_history(runtime, selection, prior=history)
    else:
        wait_until(lambda: connector_ready(runtime), "CONNECTOR_NOT_READY")
    insist(
        registered_config(runtime, expected, ordered=False),
        "CONNECTOR_MISSING",
    )
    return observed


def observe_selected_cdc(runtime, selection, *, discover_schema=False):
    """分離境界を検証し、データ作成前の未生成と異常を区別する。"""
    expected = connector_contract(
        runtime.values,
        selection,
        discover_schema=discover_schema,
        namespace=active_namespace(runtime),
    )
    layout = configured_topic_layout(selection, active_namespace(runtime))
    runtime.container(BROKER, "KAFKA_IMAGE", {"broker"})
    wait_until(lambda: broker_ready(runtime), "BROKER_NOT_READY")
    observed = describe_selected_topics(runtime)
    infrastructure, data = selected_topic_policies(
        layout, active_namespace(runtime)
    )
    missing = sorted(infrastructure.keys() - observed)
    expected_data = data.keys() - observed
    for name, policy in (infrastructure | data).items():
        if name in observed:
            check_topic(runtime, name, policy)

    # REST の設定値やタスクのエラー本文を利用者出力へ転送しない。
    ident = runtime.container(
        CONNECT, "CONNECT_IMAGE", {"broker", "sql_egress"}
    )
    runtime.check_private_sql(ident)
    wait_until(lambda: connect_ready(runtime), "CONNECT_NOT_READY")
    state = "not-registered"
    matching = None
    summary = None
    if require_own_connector(runtime):
        status, actual = runtime.http(
            "/connectors/"
            + active_namespace(runtime).connector_name
            + "/config"
        )
        insist(
            status == 200 and type(actual) is dict, "CONNECT_CONFIG_INVALID"
        )
        summary = summarize_connector_delta(actual, expected)
        matching = (
            summary["table_selection"] == "same"
            and not summary["other_connector_settings_differ"]
        )
        try:
            ready = connector_ready(runtime)
        except StageError as error:
            if str(error) != "CONNECTOR_OR_TASK_UNHEALTHY":
                raise
            ready = False
        state = "running" if ready else "not-running"
    return {
        "connector_state": state,
        "connector_matches_selection": matching,
        "connector_diff": summary,
        "infrastructure_topics_missing": missing,
        "required_data_topics_missing": (
            []
            if insists_auto_topic_setting(runtime.values)
            else sorted(expected_data)
        ),
        "existing_data_topics": sorted(observed.intersection(layout.data)),
        "data_topics": layout.observe_data(observed),
        "sqlserver_source_readiness": "unobserved",
    }


@contextmanager
def bootstrap_scope_lock(namespace):
    """同じ実行ユーザーのproject・資源prefixに対する初期化を直列化する。"""
    directory = Path.home() / ".foundation-r-cdc-bootstrap-locks"
    insist(directory.resolve() == directory, "CDC_BOOTSTRAP_LOCK_UNSAFE")
    directory.mkdir(mode=0o700, exist_ok=True)
    attributes = directory.lstat()
    insist(
        stat.S_ISDIR(attributes.st_mode)
        and stat.S_IMODE(attributes.st_mode) == 0o700
        and attributes.st_uid == os.getuid(),
        "CDC_BOOTSTRAP_LOCK_UNSAFE",
    )
    keys = sorted(
        {
            "project-" + namespace.compose_project,
            "resource-" + namespace.resource_prefix,
        }
    )
    with ExitStack() as stack:
        for key in keys:
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(directory / key, flags, 0o600)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            insist(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_nlink == 1,
                "CDC_BOOTSTRAP_LOCK_UNSAFE",
            )
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise StageError("CDC_BOOTSTRAP_SCOPE_BUSY") from exc
        yield


def require_new_state_receipt(path):
    """作成済み・保護不足の記録先では初期化を実行しない。"""
    insist(
        path is not None and path.is_absolute(), "CDC_BOOTSTRAP_STATE_REQUIRED"
    )
    parent = path.parent
    insist(
        parent.resolve() == parent
        and parent.is_dir()
        and parent.stat().st_uid == os.getuid()
        and parent.stat().st_mode & 0o077 == 0
        and not path.exists()
        and not path.is_symlink()
        and path.name != "local-poc-image-lock.json",
        "CDC_BOOTSTRAP_STATE_PATH_UNSAFE",
    )


def bootstrap_new_cdc(runtime, selection, receipt):
    """broker、全topic、Connect、登録を順に実施する初回専用の入口。"""
    insist(
        not insists_auto_topic_setting(runtime.values),
        "CDC_BOOTSTRAP_REQUIRES_TOPIC_PRECREATION",
    )
    require_new_state_receipt(receipt)
    with bootstrap_scope_lock(active_namespace(runtime)):
        runtime.require_fresh_compose_scope()
        runtime.require_bootstrap_worker_absent()
        runtime.require_fresh_compose_scope()
        _bootstrap_and_record(runtime, selection, receipt)


def _bootstrap_and_record(runtime, selection, receipt):
    """ロックを持った新規クラスタだけを起動して継続点を保存する。"""
    runtime.compose_start(BROKER)
    runtime.container(BROKER, "KAFKA_IMAGE", {"broker"})
    wait_until(lambda: broker_ready(runtime), "BROKER_NOT_READY")
    existing = describe_selected_topics(runtime) - BROKER_NATIVE
    if existing:
        namespace = active_namespace(runtime)
        layout = configured_topic_layout(selection, namespace)
        expected = {*layout.infrastructure, *layout.data}
        if expected - existing:
            refuse_incomplete_topics(
                expected, existing, namespace.data_prefix, initialize=True
            )
        raise StageError("CDC_BOOTSTRAP_REQUIRES_EMPTY_CLUSTER")
    ensure_selected_topics(runtime, selection, initialize=True)
    runtime.require_bootstrap_worker_absent()
    runtime.compose_start(CONNECT)
    register(runtime, create=True, selection=selection)
    current = None

    def state_is_committed():
        nonlocal current
        try:
            current = runtime_state(runtime, selection, allow_pending=True)
        except BootstrapStatePending:
            return False
        return True

    wait_until(
        state_is_committed,
        "CDC_BOOTSTRAP_STATE_NOT_CAPTURED: "
        "verify committed data changes and run capture-state; "
        "do not rerun bootstrap",
    )
    output_state(receipt, current, max_bytes=512 * 1024)


def describe_table_selection(path, selection, namespace=LEGACY_NAMESPACE):
    """秘密設定を読まず、テーブル選択が導く期待値だけを返す。"""
    expected = configured_topic_layout(selection, namespace)
    return {
        "table_config_version": 1,
        "table_config_path": str(path),
        "table_config_sha256": selection.sha256,
        "database": selection.database,
        "configured_tables": selection.configured_tables,
        "enabled_tables": selection.enabled_tables,
        "expected_data_topics": expected.data,
        "infrastructure_topics": expected.infrastructure,
        "connector_name": namespace.connector_name,
        "topic_prefix": namespace.data_prefix,
        "table.include.list": selection.table_include_list,
    }


def main():
    """成功メッセージのみを表示し、診断に非公開値を埋め込まない。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument(
        "--config-root",
        type=Path,
        help="config.json を置いた設定ルート。絶対パスで指定します",
    )
    parser.add_argument("--table-config", type=Path)
    parser.add_argument("--namespace-config", type=Path)
    parser.add_argument("--legacy-demo", action="store_true")
    parser.add_argument("--discover-isolated-db-schema", action="store_true")
    parser.add_argument("--oci-receipt", type=Path)
    parser.add_argument("--local-poc", action="store_true")
    parser.add_argument("--state-receipt", type=Path)
    parser.add_argument("--topic-map", type=Path)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--update-existing", action="store_true")
    parser.add_argument(
        "operation",
        choices=(
            "plan",
            "verify-local",
            "validate-config",
            "diff",
            "topics",
            "register",
            "check",
            "capture-state",
            "bootstrap",
            "check-broker",
            "write-map",
        ),
    )
    args = parser.parse_args()
    try:
        namespace = None
        operator = None
        project_root = args.config_root or os.environ.get(
            "FOUNDATION_R_CDC_CONFIG_HOME"
        )
        use_default_config = (
            args.operation
            in {
                "plan",
                "check",
                "diff",
                "bootstrap",
                "capture-state",
                "check-broker",
            }
            and args.env_file is None
            and args.table_config is None
            and not args.legacy_demo
        )
        if project_root or use_default_config:
            insist(
                args.namespace_config is None, "CDC_NAMESPACE_OPTION_CONFLICT"
            )
            layout = resolve_layout(
                home=Path.home(),
                uid=os.getuid(),
                environment=os.environ,
                config_root=args.config_root,
            )
            insist(
                args.operation
                in {
                    "plan",
                    "check",
                    "diff",
                    "capture-state",
                    "bootstrap",
                    "check-broker",
                    "topics",
                    "register",
                }
                and not args.local_poc
                and not args.legacy_demo,
                "CDC_CONFIG_ROOT_OPERATION_UNSUPPORTED",
            )
            if args.state_receipt is not None:
                receipt = args.state_receipt
                insist(
                    receipt.is_absolute()
                    and ".." not in receipt.parts
                    and receipt != layout.receipts
                    and receipt.is_relative_to(layout.receipts),
                    "CDC_CONFIG_ROOT_RECEIPT_OUTSIDE_DATA",
                )
            insist(
                all(
                    candidate is None or candidate.is_absolute()
                    for candidate in (args.env_file, args.table_config)
                ),
                "CDC_PLACEMENT_ABSOLUTE_OVERRIDE_REQUIRED",
            )
            operator = load_operator_config(layout)
            namespace = load_namespace_config(
                operator.namespace_config, private_root=layout.config
            )
            if args.env_file is None:
                args.env_file = operator.env_file
            if args.table_config is None:
                args.table_config = operator.table_config
        elif args.namespace_config is not None:
            insist(
                args.namespace_config.is_absolute()
                and args.table_config is not None
                and not args.legacy_demo,
                "CDC_NAMESPACE_REQUIRES_EXPLICIT_TABLE_CONFIG",
            )
            namespace = load_namespace_config(args.namespace_config)
        discover_schema = args.discover_isolated_db_schema
        insist(
            not args.update_existing
            or (
                args.operation == "register"
                and args.table_config is not None
                and not args.initialize
                and discover_schema
            ),
            "CDC_UPDATE_REQUIRES_ISOLATED_SCHEMA_AND_EXPLICIT_SELECTION",
        )
        insist(
            not discover_schema
            or (
                args.table_config is not None
                and args.operation
                in {"plan", "register", "check", "diff", "capture-state"}
            ),
            "CDC_DISCOVERY_REQUIRES_TABLE_CONFIG",
        )
        if args.operation == "validate-config":
            insist(
                args.table_config is not None
                and not any(
                    (
                        args.env_file,
                        args.legacy_demo,
                        args.oci_receipt,
                        args.local_poc,
                        args.state_receipt,
                        args.topic_map,
                        args.initialize,
                    )
                ),
                "CDC_VALIDATE_CONFIG_OPTIONS_INVALID",
            )
            path = args.table_config.absolute()
            selection = load_table_config(path)
            print(
                json.dumps(
                    describe_table_selection(
                        path, selection, namespace or DEFAULT_NAMESPACE
                    )
                )
            )
            return 0
        insist(args.env_file is not None, "CDC_ENV_FILE_REQUIRED")
        insist(
            args.legacy_demo != (args.table_config is not None),
            "CDC_EXPLICIT_TABLE_CONFIG_OR_LEGACY_DEMO_REQUIRED",
        )
        selection = None
        path = None
        if args.table_config is not None:
            # 新しい観測モードを厳密な復旧証跡の検査と混同しない。
            insist(
                args.operation
                in {
                    "plan",
                    "check",
                    "topics",
                    "register",
                    "diff",
                    "capture-state",
                    "bootstrap",
                    "check-broker",
                }
                and (
                    not args.initialize
                    or args.operation in {"topics", "register"}
                )
                and args.topic_map is None
                and (
                    args.state_receipt is None
                    or args.operation
                    in {"check", "capture-state", "check-broker", "bootstrap"}
                ),
                "CDC_TABLE_CONFIG_OPTIONS_UNSUPPORTED",
            )
            path = args.table_config.absolute()
            if operator is None:
                selection = load_table_config(path)
            else:
                table_root = (
                    layout.config
                    if path.is_relative_to(layout.config)
                    else path.parent
                )
                selection = load_table_config(path, private_root=table_root)
        insist(
            args.operation != "diff" or selection is not None,
            "CDC_DIFF_REQUIRES_TABLE_CONFIG",
        )
        if operator is None:
            values = read_settings(args.env_file)
        else:
            env_root = (
                layout.config
                if args.env_file.is_relative_to(layout.config)
                else args.env_file.parent
            )
            values = read_settings(args.env_file, private_root=env_root)
        if discover_schema:
            insist(
                not args.local_poc
                and hosted_fixture(os.environ)
                and values["SQL_HOST"] == "cdc-infrastructure-sql",
                "CDC_SCHEMA_DISCOVERY_HOSTED_FIXTURE_ONLY",
            )
        if namespace is not None:
            if namespace.effective_sha256 != LEGACY_NAMESPACE.effective_sha256:
                insist(
                    namespace.compose_project
                    not in {
                        LEGACY_NAMESPACE.compose_project,
                        LEGACY_NAMESPACE.resource_prefix,
                    }
                    and namespace.resource_prefix
                    not in {
                        LEGACY_NAMESPACE.compose_project,
                        LEGACY_NAMESPACE.resource_prefix,
                    },
                    "CDC_NAMESPACE_REQUIRES_SEPARATE_RESOURCES",
                )
            if operator is not None:
                for key in ("SQL_PROPERTIES_FILE", "TRUSTSTORE_FILE"):
                    if key not in values:
                        continue
                    secret = Path(values[key])
                    insist(
                        secret.is_absolute()
                        and ".." not in secret.parts
                        and secret != layout.secrets
                        and secret.is_relative_to(layout.secrets),
                        "CDC_CONFIG_ROOT_SECRET_OUTSIDE_STANDARD_ROOT",
                    )
            insist(
                values["SQL_HOST"].casefold().rstrip(".")
                != namespace.broker_alias.casefold(),
                "CDC_NAMESPACE_SQL_ALIAS_CONFLICT",
            )
        if args.operation == "bootstrap":
            insist(
                selection is not None
                and namespace is not None
                and namespace.effective_sha256
                != LEGACY_NAMESPACE.effective_sha256
                and not args.initialize,
                "CDC_BOOTSTRAP_REQUIRES_NEW_EXPLICIT_NAMESPACE",
            )
        if selection is not None:
            insist(
                selection.database == values["SQL_DATABASE"],
                "CDC_TABLE_DATABASE_MISMATCH",
            )
        offline = (
            archive_selection(args.oci_receipt) if args.oci_receipt else None
        )
        # 既存の承認経路を優先し、ローカルPoCへ降格しない。
        # digestとローカルタグの混在も、従来の照合で拒否する。
        local_poc = (
            args.local_poc
            and args.oci_receipt is None
            and not any(
                re.fullmatch(REFERENCE, values[key]) for key in IMAGE_KEYS
            )
        )
        runtime_options = {"offline": offline, "local_poc": local_poc}
        if namespace is not None:
            runtime_options["namespace"] = namespace
        runtime = Runtime(args.env_file, values, **runtime_options)
        if discover_schema:
            # 検証済みOCIと、この専用CIの両イメージ証跡だけを受理する。
            insist(
                all(runtime.images.get(key) is not None for key in IMAGE_KEYS),
                "CDC_SCHEMA_DISCOVERY_IMAGE_PROOF_REQUIRED",
            )
        insist(
            (args.topic_map is not None) == (args.operation == "write-map"),
            "TOPIC_MAP_PATH_OPTION_MISMATCH",
        )
        if local_poc:
            insist(
                args.operation
                in {
                    "plan",
                    "topics",
                    "register",
                    "check",
                    "diff",
                    "capture-state",
                    "bootstrap",
                    "check-broker",
                },
                "LOCAL_POC_OPERATION_UNSUPPORTED",
            )
            insist(
                args.operation != "plan"
                or not (args.initialize or args.state_receipt),
                "UNEXPECTED_INITIALIZATION_OR_STATE_OPTION",
            )
            runtime.approve_local_poc(
                args.env_file, plan=args.operation == "plan"
            )
        if args.operation == "bootstrap":
            if offline is not None:
                runtime.preflight_local()
            bootstrap_new_cdc(runtime, selection, args.state_receipt)
            print(
                json.dumps(
                    {"cdc_infra_operation": "bootstrap", "result": "ok"}
                )
            )
            return 0
        if (
            selection is not None
            and args.state_receipt is None
            and args.operation not in {"capture-state", "check-broker"}
        ):
            result = {
                "cdc_infra_operation": args.operation,
                **describe_table_selection(
                    path, selection, active_namespace(runtime)
                ),
                "isolated_database_schema_discovery": discover_schema,
                "compose_project": active_namespace(runtime).compose_project,
                "kafka_bootstrap": active_namespace(runtime).bootstrap,
                "data_topic_creation": (
                    "connect"
                    if insists_auto_topic_setting(values)
                    else "precreate"
                ),
                "sql_tls_mode": (
                    "poc" if trust_server_certificate(values) else "verified"
                ),
            }
            if namespace is not None:
                selection_pairs = tuple(
                    (table.schema, table.table)
                    for table in selection.tables
                    if table.enabled
                )
                internal_topics = namespace.infrastructure_topics
                identity = namespace.effective_sha256
                result.update(
                    {
                        "compose_start_performed": False,
                        "operator_config_sha256": operator.sha256
                        if operator
                        else None,
                        "namespace_config_sha256": namespace.sha256,
                        "effective_namespace_sha256": identity,
                        "compose_project": namespace.compose_project,
                        "compose_non_secret_variables": namespace_environment(
                            namespace
                        ),
                        "connector_name": namespace.connector_name,
                        "topic_prefix": namespace.data_prefix,
                        "infrastructure_topics": internal_topics,
                        "expected_data_topics": namespace.expected_data_topics(
                            selection.database, selection_pairs
                        ),
                    }
                )
            exit_code = 0
            if args.operation == "topics":
                if offline is not None:
                    runtime.preflight_local()
                result["existing_data_topics"] = ensure_selected_topics(
                    runtime, selection, initialize=args.initialize
                )
            elif args.operation == "register":
                if offline is not None:
                    runtime.preflight_local()
                if args.update_existing:
                    result["existing_data_topics"] = update_selected_connector(
                        runtime, selection
                    )
                else:
                    result["existing_data_topics"] = register(
                        runtime,
                        create=args.initialize,
                        selection=selection,
                        discover_schema=discover_schema,
                    )
                result["connector_state"] = "running"
            elif args.operation in {"check", "diff"}:
                observed = observe_selected_cdc(
                    runtime, selection, discover_schema=discover_schema
                )
                result.update(observed)
                if args.operation == "check":
                    exit_code = int(
                        bool(observed["infrastructure_topics_missing"])
                        or bool(observed["required_data_topics_missing"])
                        or observed["connector_state"] != "running"
                        or observed["connector_matches_selection"] is not True
                    )
            print(json.dumps(result))
            return exit_code
        if args.operation in {"topics", "register"}:
            insist(
                args.initialize and args.state_receipt is None,
                "EXPLICIT_FIRST_INITIALIZATION_REQUIRED",
            )
            if offline is not None:
                runtime.preflight_local()
            if args.operation == "topics":
                topics(runtime, create=True)
            else:
                register(runtime, create=True)
        elif args.operation in {"check", "check-broker", "capture-state"}:
            insist(
                not args.initialize and args.state_receipt is not None,
                "CONTINUITY_RECEIPT_REQUIRED",
            )
            receipt_cap = (512 if selection is not None else 16) * 1024
            if args.operation != "capture-state":
                path = args.state_receipt.absolute()
                private_file(path, "PRIVATE_STATE_RECEIPT_REQUIRED")
                with path.open("rb") as stream:
                    raw = stream.read(receipt_cap + 1)
                insist(len(raw) <= receipt_cap, "STATE_RECEIPT_TOO_LARGE")
                saved = validate_state(
                    json.loads(raw, object_pairs_hook=unique_json),
                    values,
                    selection,
                    active_namespace(runtime),
                )
            if args.operation == "check-broker":
                require_safe_broker_restore(runtime, saved, selection)
            else:
                register(
                    runtime,
                    create=False,
                    selection=selection,
                    discover_schema=discover_schema,
                )
                current = runtime_state(runtime, selection)
                if args.operation == "check":
                    compare_state(saved, current)
                else:
                    output_state(
                        args.state_receipt, current, max_bytes=receipt_cap
                    )
        elif args.initialize or args.state_receipt is not None:
            raise StageError("UNEXPECTED_INITIALIZATION_OR_STATE_OPTION")
        elif args.operation == "verify-local":
            insist(offline is not None, "APPROVED_OCI_RECEIPT_REQUIRED")
            runtime.preflight_local()
        elif args.operation == "write-map":
            mapping = sequence_map(values["SQL_DATABASE"])
            output_state(args.topic_map, {"topics": mapping})
        print(
            json.dumps(
                {
                    "cdc_infra_operation": args.operation,
                    "result": "ok",
                    "sql_tls_mode": (
                        "poc"
                        if trust_server_certificate(values)
                        else "verified"
                    ),
                    **(
                        {"table_profile": "legacy-demo"}
                        if selection is None
                        else describe_table_selection(
                            path, selection, active_namespace(runtime)
                        )
                    ),
                    "topic_count": len(
                        proof_topics(
                            values, selection, active_namespace(runtime)
                        )
                    ),
                }
            )
        )
    except (
        StageError,
        local_images.LocalImageError,
        TableConfigError,
        TopicLayoutError,
        PathLayoutError,
        OperatorConfigError,
        NamespaceConfigError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.TimeoutExpired,
    ):
        print("CDC_INFRA_PRIVATE_INPUT_OR_RESPONSE_INVALID", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
