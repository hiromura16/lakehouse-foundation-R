"""KafkaやSQLへ接続せず、CDC基盤の隔離と拒否条件を検証する。"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cdc_infrastructure as stage  # noqa: E402
from cdc_infrastructure_images import OCI_MANIFEST, local_tag  # noqa: E402
from cdc_namespace_config import (  # noqa: E402
    DEFAULT_NAMESPACE,
    LEGACY_NAMESPACE,
    namespace_environment,
)
from cdc_table_config import parse_table_config  # noqa: E402


def synthetic_value():
    """外部に接続しない合成の契約入力。"""
    return {
        "SQL_HOST": "sql.example.invalid",
        "SQL_PORT": "1433",
        "SQL_CERT_HOST": "sql.example.invalid",
        "SQL_DATABASE": "synthetic",
        "CLUSTER_ID": "QfT-5yMEQru5z7XQ5pDttw",
        "KAFKA_IMAGE": "example.invalid/kafka@sha256:" + "a" * 64,
    }


def synthetic_table():
    """1つの正式な入力経路で汎用CDCの表契約を作る。"""
    return parse_table_config(
        b'{"schema_version":1,"source":{"database":"synthetic"},"tables":['
        b'{"schema":"selection","table":"events","enabled":true,'
        b'"primary_key":["id"],"current_state":true,'
        b'"capture_generation":"capture-' + b"a" * 64 + b'"}]}'
    )


class PrivateSqlHelperTest(unittest.TestCase):
    """秘密の値を出さない固定シェルを無害な合成ファイルで検証する。"""

    def setUp(self):
        """ローカルではコンテナのUID照合以外の処理を実行する。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.properties = self.root / "synthetic.properties"
        self.store = self.root / "synthetic.p12"
        # 実UID変更はhosted隔離試験だけ。単体試験ではidだけ固定する。
        ident = self.root / "id"
        ident.write_text("#!/bin/sh\nprintf '1001\\n'\n")
        ident.chmod(0o700)
        self.env = {"PATH": f"{self.root}:{os.environ['PATH']}"}

    def probe(self, mode, contents, status):
        """全ての成功・失敗でstdout/stderrが空になる。"""
        self.properties.write_bytes(contents)
        result = subprocess.run(
            [
                "/bin/sh",
                "-s",
                "--",
                mode,
                str(self.properties),
                str(self.store),
            ],
            input=stage.SQL_INPUT_PROBE.read_bytes(),
            capture_output=True,
            timeout=15,
            env=self.env,
            check=False,
        )
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (status, b"", b""),
        )

    def test_poc_exact_keys_and_sanitized_failures(self):
        """重複・追加・空値・継続・NULは受け入れない。"""
        good = b"user=reader\npassword=synthetic-value\n"
        self.probe("poc", good, 0)
        for bad in (
            b"password=second",
            b"truststorePassword=not-needed",
            b"username=extra",
            b"malformed",
            b"comment=escaped\\",
            b"user=external\x00marker",
        ):
            self.probe("poc", good + bad + b"\n", 21)
        self.probe("poc", b"user=reader\npassword= \n", 21)
        self.probe("poc", b"user=reader\npassword=continues\\\n", 21)

    @staticmethod
    def store_without_mac(content):
        """合成PFXの外側からだけMacDataを外したテストデータを作る。"""

        def read_length(offset):
            size = content[offset]
            if size < 128:
                return offset + 1, size
            start = offset + 1
            end = start + size - 128
            return end, int.from_bytes(content[start:end], "big")

        start, _ = read_length(1)
        cursor = start
        for _ in range(2):
            body, size = read_length(cursor + 1)
            cursor = body + size
        payload = content[start:cursor]
        length = len(payload).to_bytes(
            (len(payload).bit_length() + 7) // 8, "big"
        )
        return bytes((48, 128 + len(length))) + length + payload

    @unittest.skipUnless(shutil.which("keytool"), "Java keytoolがない")
    def test_verified_store_integrity_and_certificates(self):
        """正規X.509、間違ったパスワード、MACなし、証明書なしを区別する。"""
        good = (
            b"user=reader\npassword=synthetic-value\n"
            b"truststorePassword=synthetic-fixture\n"
        )
        options = [
            "-storetype",
            "PKCS12",
            "-keystore",
            str(self.store),
            "-storepass:file",
            "/dev/stdin",
            "-alias",
            "fixture",
        ]

        def keytool(*args):
            """合成のJavaストアを作成し、秘密はstdinだけに渡す。"""
            subprocess.run(
                ["keytool", *args, *options],
                input=b"synthetic-fixture\n",
                capture_output=True,
                check=True,
                timeout=20,
            )

        keytool(
            "-genkeypair",
            "-noprompt",
            "-dname",
            "CN=synthetic",
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            "1",
        )
        initial = self.store.read_bytes()
        self.probe("verified", good, 0)
        self.probe(
            "verified", good.replace(b"synthetic-fixture", b"wrong"), 23
        )
        self.probe(
            "verified", good.replace(b"synthetic-fixture", b"has space"), 22
        )
        self.store.write_bytes(self.store_without_mac(initial))
        self.probe("verified", good, 23)
        self.store.write_bytes(initial + b"trailing")
        self.probe("verified", good, 23)
        self.store.write_bytes(b"malformed")
        self.probe("verified", good, 23)
        self.store.write_bytes(initial)
        keytool("-delete")
        self.probe("verified", good, 23)


class ContractTests(unittest.TestCase):
    """入力とモデルの不変条件。"""

    def test_migration_aliases_fail_closed(self):
        """旧設定だけ、同値の新旧併記、異なる値、同じキーの重複を区別する。"""
        values = dict(
            synthetic_value(),
            SQL_PROPERTIES_FILE="/synthetic/sql.properties",
            TRUSTSTORE_FILE="/synthetic/truststore.p12",
        )

        def lines(prefix):
            return "".join(f"{prefix}{k}={v}\n" for k, v in values.items())

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "site.env"
            for data, failure in (
                (lines(stage.ENV_PREFIX), None),
                (lines(stage.LEGACY_ENV_PREFIX), None),
                (
                    lines(stage.LEGACY_ENV_PREFIX) + lines(stage.ENV_PREFIX),
                    None,
                ),
                (
                    lines(stage.ENV_PREFIX)
                    + f"{stage.LEGACY_ENV_PREFIX}SQL_PORT=1434\n",
                    "SETTINGS_ALIAS_CONFLICT",
                ),
                (lines(stage.ENV_PREFIX) * 2, "DUPLICATE_SETTINGS_KEY"),
            ):
                path.write_text(data, encoding="utf-8")
                with patch.object(stage, "private_file"):
                    if failure:
                        with self.assertRaisesRegex(stage.StageError, failure):
                            stage.read_settings(path)
                    else:
                        self.assertEqual(stage.read_settings(path), values)
            with patch.dict(
                stage.os.environ,
                {
                    stage.ENV_PREFIX + "SQL_PORT": "9",
                    stage.LEGACY_ENV_PREFIX + "SQL_PORT": "8",
                },
            ):
                runtime = stage.Runtime(path, values)
            self.assertEqual(
                runtime.environment[stage.ENV_PREFIX + "SQL_PORT"], "1433"
            )
            self.assertNotIn(
                stage.LEGACY_ENV_PREFIX + "SQL_PORT", runtime.environment
            )

    def test_canonical_topics_and_connector(self):
        """管理トピックと任意表の保持・境界の取り違えを検出する。"""
        values = synthetic_value()
        topics = stage.topic_contract(
            synthetic_table(), stage.LEGACY_NAMESPACE
        )
        self.assertEqual(len(topics), 5)
        self.assertEqual(
            topics[f"{stage.PREFIX}.synthetic.selection.events"],
            {
                "cleanup.policy": "delete",
                "retention.ms": "259200000",
                "retention.bytes": "-1",
            },
        )
        self.assertEqual(
            topics[stage.HISTORY],
            {
                "cleanup.policy": "delete",
                "retention.ms": "-1",
                "retention.bytes": "-1",
            },
        )
        for kind in ("config", "offset", "status"):
            self.assertEqual(
                topics[f"{stage.PREFIX}-connect-{kind}"],
                {
                    "cleanup.policy": "compact",
                    "retention.ms": "-1",
                    "retention.bytes": "-1",
                },
            )
        contract = stage.connector_contract(values, synthetic_table())
        self.assertEqual(contract["driver.encrypt"], "true")
        self.assertEqual(contract["driver.trustServerCertificate"], "false")
        self.assertEqual(contract["data.query.mode"], "function")
        self.assertEqual(
            contract["database.password"],
            ("${file:/run/stage3/sql.properties:password}"),
        )
        self.assertEqual(contract["table.include.list"], r"selection\.events")
        self.assertNotIn("column.include.list", contract)
        self.assertEqual(contract["value.converter.schemas.enable"], "true")

    def test_log_sanitize_pattern_preserves_upstream_categories(self):
        """標準の全分類と混在する大小文字を秘匿し、通常キーは残す。"""
        for poc in ("true", "false"):
            values = synthetic_value()
            values[stage.TLS_MODE_KEY] = poc
            contract = stage.connector_contract(values, synthetic_table())
            pattern = re.compile(contract["custom.sanitize.pattern"])
            for key in (
                "driver.trustStorePassword",
                "database.password",
                "EXAMPLE.SECRET",
                "consumer.SASL.JAAS.CONFIG",
                "basic.auth.user.info",
                "registry.auth.client-secret",
                "credentials.json",
                "connectionString",
                "connection.string",
            ):
                self.assertIsNotNone(pattern.fullmatch(key), key)
            for key in ("driver.trustStore", "database.user", "topic.prefix"):
                self.assertIsNone(pattern.fullmatch(key), key)
            self.assertEqual(
                contract.get("driver.trustStorePassword"),
                None
                if poc == "true"
                else ("${file:/run/stage3/sql.properties:truststorePassword}"),
            )

    def test_poc_mode_requires_explicit_small_contract(self):
        """PoCには検証用の値やマウントが混ざらない。"""
        values = synthetic_value()
        paths = stage.compose_files(values)
        self.assertEqual(len(paths), 4)
        values[stage.TLS_MODE_KEY] = "true"
        config = stage.connector_contract(values, synthetic_table())
        self.assertEqual(config["driver.encrypt"], "true")
        self.assertEqual(config["driver.trustServerCertificate"], "true")
        self.assertFalse(
            {
                "driver.hostNameInCertificate",
                "driver.trustStore",
                "driver.trustStorePassword",
            }
            & config.keys()
        )
        self.assertEqual(stage.compose_files(values), paths[:2])
        for bad in ("True", "1", "FALSE", ""):
            with self.assertRaisesRegex(
                stage.StageError, "SQL_TLS_MODE_INVALID"
            ):
                stage.compose_files(values | {stage.TLS_MODE_KEY: bad})

    def test_sql_input_metadata_only_exact_owner_mode_and_paths(self):
        """SQLのbindに必要なメタデータだけを検査する。"""
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sql.properties"
            path.write_bytes(b"unreadable contents must never matter here")
            path.chmod(0o600)
            parent = Path(root) / "alias"
            parent.symlink_to(root, target_is_directory=True)
            alias = Path(root) / "link"
            alias.symlink_to(path)
            with patch.object(Path, "open", side_effect=AssertionError):
                stage.private_file(
                    path, "REJECT", owner=os.getuid(), mode=0o600
                )
                for invalid, owner, mode in (
                    (path.relative_to(root), os.getuid(), 0o600),
                    (alias, os.getuid(), 0o600),
                    (parent / path.name, os.getuid(), 0o600),
                    (Path(root), os.getuid(), 0o600),
                    (path, os.getuid() + 1, 0o600),
                ):
                    with self.subTest(invalid=invalid.name, owner=owner):
                        with self.assertRaises(stage.StageError):
                            stage.private_file(
                                invalid, "REJECT", owner=owner, mode=mode
                            )
                for mode in (0o400, 0o640, 0o660):
                    path.chmod(mode)
                    with self.assertRaises(stage.StageError):
                        stage.private_file(
                            path, "REJECT", owner=os.getuid(), mode=0o600
                        )

    def test_plan_reads_only_settings_not_private_sql_inputs(self):
        """平文を開かず、1001/0600を両ファイルに要求する。"""
        with tempfile.TemporaryDirectory() as root:
            values = dict(
                synthetic_value(),
                SQL_PROPERTIES_FILE=str(Path(root) / "private.properties"),
                TRUSTSTORE_FILE=str(Path(root) / "private.p12"),
            )
            config = Path(root) / "settings.env"
            config.write_text(
                "".join(
                    f"{stage.ENV_PREFIX}{k}={v}\n" for k, v in values.items()
                )
            )
            original = Path.open

            def settings_only(path, *args, **kwargs):
                """同一の設定env以外のopenは失敗である。"""
                self.assertEqual(path, config)
                return original(path, *args, **kwargs)

            with (
                patch.object(Path, "open", settings_only),
                patch.object(stage, "private_file") as metadata,
            ):
                self.assertEqual(stage.read_settings(config), values)
            for item in ("SQL_PROPERTIES_FILE", "TRUSTSTORE_FILE"):
                metadata.assert_any_call(
                    Path(values[item]),
                    "PRIVATE_SQL_INPUT_REQUIRED",
                    owner=1001,
                    mode=0o600,
                )

    def test_no_mutable_or_wrong_job_ci_images(self):
        """ローカルCIタグで配備時の固定参照を迂回できないこと。"""
        values = synthetic_value()
        self.assertEqual(
            stage.image_selection(values, {}), dict.fromkeys(stage.IMAGE_KEYS)
        )
        ci_key = "CDC_INFRA_KAFKA_CI_IMAGE_CONFIG"
        manifest_key = "CDC_INFRA_KAFKA_CI_IMAGE_MANIFEST"
        config_id = "sha256:" + "a" * 64
        manifest = "sha256:" + "b" * 64
        values["KAFKA_IMAGE"] = local_tag("kafka", "ci", config_id)
        with self.assertRaisesRegex(stage.StageError, "IMAGE_NOT_IMMUTABLE"):
            stage.image_selection(values, {})
        with self.assertRaisesRegex(stage.StageError, "CI_IMAGE_FORBIDDEN"):
            stage.image_selection(values, {ci_key: config_id})
        environment = {
            ci_key: config_id,
            manifest_key: manifest,
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Linux",
            "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-r",
            "GITHUB_EVENT_NAME": "push",
        }
        self.assertEqual(
            stage.image_selection(values, environment)["KAFKA_IMAGE"],
            {"manifest": manifest, "config": config_id},
        )
        dispatch = environment | {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_WORKFLOW_REF": (
                "hiromura16/lakehouse-foundation-R/.github/workflows/"
                "cdc-infrastructure.yml@refs/heads/main"
            ),
        }
        self.assertTrue(stage.hosted_fixture(dispatch))
        self.assertFalse(
            stage.hosted_fixture(dispatch | {"GITHUB_REF": "refs/heads/other"})
        )
        self.assertFalse(
            stage.hosted_fixture(dispatch | {"GITHUB_WORKFLOW_REF": "other"})
        )
        no_manifest = {
            k: v for k, v in environment.items() if k != manifest_key
        }
        with self.assertRaisesRegex(
            stage.StageError, "CI_IMAGE_PROOF_MISMATCH"
        ):
            stage.image_selection(values, no_manifest)
        with self.assertRaisesRegex(
            stage.StageError, "CI_IMAGE_PROOF_MISMATCH"
        ):
            stage.image_selection(
                values, environment | {manifest_key: config_id}
            )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "event.json"
            path.write_text(
                json.dumps(
                    {
                        "pull_request": {
                            "head": {
                                "repo": {
                                    "full_name": "fork/lakehouse-foundation-r"
                                }
                            }
                        }
                    }
                )
            )
            environment.update(
                GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH=str(path)
            )
            with self.assertRaisesRegex(
                stage.StageError, "CI_IMAGE_FORBIDDEN"
            ):
                stage.image_selection(values, environment)

    def test_image_producer_and_compose_topics_use_runtime_namespace(self):
        """実CLIの別名とCompose・契約・説明の名前をdaemonなしで照合。"""
        values = synthetic_value()
        ci_env = {
            "GITHUB_ACTIONS": "true",
            "RUNNER_ENVIRONMENT": "github-hosted",
            "RUNNER_OS": "Linux",
            "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-r",
            "GITHUB_EVENT_NAME": "push",
        }
        approved = {}
        docs = (stage.ROOT / "docs/reviews/cdc-infrastructure.md").read_text()
        for kind, digit in (("kafka", "a"),):
            config = "sha256:" + digit * 64
            manifest = "sha256:" + "c" * 64
            key = kind.upper() + "_IMAGE"
            result = subprocess.run(
                [
                    sys.executable,
                    str(stage.ROOT / "scripts/cdc_infrastructure_images.py"),
                    "local-tag",
                    kind,
                    "ci",
                    "--config",
                    config,
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            ci_tag = result.stdout.strip()
            self.assertEqual(ci_tag, local_tag(kind, "ci", config))
            self.assertIn(
                f"{local_tag(kind, 'oci', config).rsplit('-', 1)[0]}-<config>",
                docs,
            )
            values[key] = ci_tag
            ci_env[f"CDC_INFRA_{kind.upper()}_CI_IMAGE_CONFIG"] = config
            ci_env[f"CDC_INFRA_{kind.upper()}_CI_IMAGE_MANIFEST"] = manifest
            approved[key] = {"config": config, "manifest": manifest}
        self.assertEqual(stage.image_selection(values, ci_env), approved)
        obsolete = values | {
            "KAFKA_IMAGE": values["KAFKA_IMAGE"].replace("-cdc-", "-")
        }
        with self.assertRaisesRegex(
            stage.StageError, "CI_IMAGE_PROOF_MISMATCH"
        ):
            stage.image_selection(obsolete, ci_env)
        raw = (stage.ROOT / "compose.cdc.infrastructure.yaml").read_text()
        current = namespace_environment(LEGACY_NAMESPACE)
        future = namespace_environment(DEFAULT_NAMESPACE)

        def render(text, settings):
            """Compose が展開する検証済みのキーだけを合成する。"""
            for key, value in future.items():
                expression = "${" + key + ":-" + value + "}"
                self.assertIn(expression, text)
                text = text.replace(expression, settings[key])
            return yaml.safe_load(text)

        config = render(raw, current)
        projected = render(raw, future)
        self.assertEqual(projected["name"], DEFAULT_NAMESPACE.compose_project)
        self.assertEqual(
            projected["volumes"]["broker_log"]["name"],
            DEFAULT_NAMESPACE.resource_prefix + "_broker_log",
        )
        self.assertEqual(
            projected["services"][stage.CONNECT]["environment"][
                "OFFSET_STORAGE_TOPIC"
            ],
            DEFAULT_NAMESPACE.offset_topic,
        )
        self.assertEqual(config["name"], stage.PROJECT)
        self.assertEqual(stage.PROJECT, "foundation-r-cdc-poc")
        for mapping in (config["volumes"], config["networks"]):
            for name, resource in mapping.items():
                self.assertEqual(
                    resource["name"], f"{stage.RESOURCE_PREFIX}_{name}"
                )
        services = config["services"]
        broker = services[stage.BROKER]
        self.assertIn("stage3-broker", broker["networks"]["broker"]["aliases"])
        self.assertEqual(
            broker["environment"]["KAFKA_ADVERTISED_LISTENERS"],
            "BROKER://stage3-broker:9092",
        )
        self.assertEqual(
            broker["environment"]["KAFKA_CONTROLLER_QUORUM_VOTERS"],
            "31@stage3-broker:9093",
        )
        self.assertEqual(
            stage.connector_contract(values, synthetic_table())[
                "schema.history.internal.kafka.bootstrap.servers"
            ],
            "stage3-broker:9092",
        )
        worker = services[stage.CONNECT]["environment"]
        self.assertEqual(worker["BOOTSTRAP_SERVERS"], stage.BOOTSTRAP)
        self.assertEqual(worker["GROUP_ID"], stage.PREFIX + "-connect")
        topics = stage.topic_contract(
            synthetic_table(), stage.LEGACY_NAMESPACE
        )
        self.assertEqual(
            {
                worker[key]
                for key in (
                    "CONFIG_STORAGE_TOPIC",
                    "OFFSET_STORAGE_TOPIC",
                    "STATUS_STORAGE_TOPIC",
                )
            },
            {key for key in topics if topics[key] == stage.COMPACT},
        )
        example = stage.ROOT / "infra/cdc-infrastructure/site.env.example"
        settings = {
            key: val
            for key, val in (
                line.split("=", 1)
                for line in example.read_text().splitlines()
                if line.startswith(stage.ENV_PREFIX)
            )
        }
        self.assertEqual(
            settings,
            {
                stage.ENV_PREFIX + key: ""
                for key in stage.REQUIRED_KEYS | stage.VERIFIED_TLS_KEYS
            }
            | {
                stage.ENV_PREFIX + stage.TLS_MODE_KEY: "false",
                stage.ENV_PREFIX + "SQL_DATABASE": "dwh_poc",
            },
        )

    def test_patch_and_build_threshold(self):
        """実行JVMのmajor・パッチレベルとbuildの境界を確認する。"""
        for release, build, expected in (
            ("21.0.12.1", "2", False),
            ("21.0.13", "9", False),
            ("21.0.13.1", "1", False),
            ("21.0.13.1", "2", True),
            ("21.0.14", "1", True),
            ("25.0.1", "8", False),
        ):
            with self.subTest(release=release, build=build):
                self.assertIs(
                    stage.java_safe(
                        f'openjdk version "{release}"\n'
                        "OpenJDK Runtime Environment "
                        f"(build {release}+{build})"
                    ),
                    expected,
                )


class RuntimeChecks(unittest.TestCase):
    """状態の削除やPRからの意図せぬ管理接続を模擬する。"""

    def test_foreign_and_partial_topics_are_not_created(self):
        """異種topicと部分消失時は、一件もtopicを作成しない。"""
        for listed, reason in (
            ("unowned\n", "TOPICS_INCOMPLETE_NO_REPAIR"),
            (stage.HISTORY + "\n", "TOPICS_INCOMPLETE_NO_REPAIR"),
        ):
            runtime = Mock(values=synthetic_value())
            runtime.broker.side_effect = [
                (
                    0,
                    f"ClusterId: {runtime.values['CLUSTER_ID']}\nLeaderId: 31",
                    "",
                ),
                (0, listed, ""),
            ]
            with (
                self.subTest(reason=reason),
                self.assertRaisesRegex(stage.StageError, reason),
            ):
                stage.ensure_selected_topics(
                    runtime, synthetic_table(), initialize=True
                )
            self.assertEqual(runtime.broker.call_count, 2)

    def test_topic_shape_and_actual_settings(self):
        """実効retentionをdescribeの宣言とは別に確認する。"""
        runtime = Mock()
        name = stage.HISTORY
        description = (
            f"Topic: {name}\tPartitionCount: 1\tReplicationFactor: 1\n"
            f"Topic: {name}\tPartition: 0\tLeader: 31\tReplicas: 31\tIsr: 31"
        )
        config = "\n".join(
            f"  {key}={value} sensitive=false synonyms={{}}"
            for key, value in stage.HISTORY_SETTINGS.items()
        )
        runtime.broker.side_effect = [(0, description, ""), (0, config, "")]
        stage.check_topic(runtime, name, stage.HISTORY_SETTINGS)
        runtime.broker.side_effect = [
            (0, description, ""),
            (
                0,
                config.replace("retention.ms=-1", "retention.ms=259200000"),
                "",
            ),
        ]
        with self.assertRaisesRegex(
            stage.StageError, "TOPIC_SETTINGS_MISMATCH"
        ):
            stage.check_topic(runtime, name, stage.HISTORY_SETTINGS)

    def test_registration_one_post_and_exact_readback(self):
        """未作成の一回POST、既存の再実行、差分停止を区別する。"""
        for status in ("absent", "already", "drift"):
            with self.subTest(status=status):
                runtime = Mock(values=synthetic_value())
                contract = stage.connector_contract(
                    runtime.values, synthetic_table()
                )
                state = status != "absent"

                def endpoint(path, *, post=None):
                    nonlocal state
                    if post is not None:
                        self.assertFalse(state)
                        self.assertEqual(path, "/connectors")
                        self.assertEqual(
                            post, {"name": stage.CONNECTOR, "config": contract}
                        )
                        state = True
                        return 201, None
                    if path == "/connectors":
                        return 200, [stage.CONNECTOR] if state else []
                    if path.endswith("/config"):
                        found = dict(contract)
                        if status == "drift":
                            found["driver.trustServerCertificate"] = "true"
                        return 200, found
                    self.fail("unexpected REST path")

                runtime.http.side_effect = endpoint
                with (
                    patch.object(stage, "ensure_selected_topics"),
                    patch.object(stage, "connect_ready", return_value=True),
                    patch.object(stage, "connector_ready", return_value=True),
                ):
                    if status == "drift":
                        with self.assertRaisesRegex(
                            stage.StageError, "CONNECTOR_CONFIG_DRIFT"
                        ):
                            stage.register(
                                runtime,
                                create=True,
                                selection=synthetic_table(),
                            )
                    else:
                        stage.register(
                            runtime, create=True, selection=synthetic_table()
                        )
                posts = [
                    item
                    for item in runtime.http.call_args_list
                    if item.kwargs.get("post")
                ]
                self.assertEqual(len(posts), int(status == "absent"))

    def test_exact_read_only_secret_files_and_no_other_mounts(self):
        """管理daemonや書込可能な秘密ファイルを受け付けない。"""
        values = dict(
            synthetic_value(),
            SQL_PROPERTIES_FILE="/synthetic/sql.properties",
            TRUSTSTORE_FILE="/synthetic/truststore.p12",
        )
        mounts = [
            {
                "Destination": "/kafka/" + kind,
                "Type": "volume",
                "Name": stage.RESOURCE_PREFIX + "_connect_" + kind,
                "RW": True,
            }
            for kind in ("data", "logs", "config")
        ]
        mounts.extend(
            {
                "Destination": target,
                "Type": "bind",
                "Source": values[key],
                "RW": False,
            }
            for target, key in (
                (stage.SQL_PROPERTIES, "SQL_PROPERTIES_FILE"),
                (stage.TRUSTSTORE, "TRUSTSTORE_FILE"),
            )
        )
        stage.check_mounts(stage.CONNECT, mounts, values)
        extra = {
            "Destination": "/synthetic-unexpected",
            "Type": "bind",
            "Source": "/synthetic",
            "RW": False,
        }
        with self.assertRaisesRegex(stage.StageError, "MOUNTS_MISMATCH"):
            stage.check_mounts(stage.CONNECT, [*mounts, extra], values)
        mounts[-1]["RW"] = True
        with self.assertRaisesRegex(stage.StageError, "MOUNTS_MISMATCH"):
            stage.check_mounts(stage.CONNECT, mounts, values)

    def test_positive_connector_and_single_running_task(self):
        """RUNNING表示だけで、task失敗や複数taskを許さない。"""
        runtime = Mock()
        data = {
            "name": stage.CONNECTOR,
            "type": "source",
            "connector": {"state": "RUNNING"},
            "tasks": [],
        }
        runtime.http.return_value = 200, data
        self.assertFalse(stage.connector_ready(runtime))
        data["tasks"] = [{"id": 0, "state": "RUNNING"}]
        self.assertTrue(stage.connector_ready(runtime))
        data["tasks"].append({"id": 1, "state": "RUNNING"})
        self.assertFalse(stage.connector_ready(runtime))
        data["tasks"][0]["state"] = "FAILED"
        with self.assertRaisesRegex(stage.StageError, "CONNECTOR_OR_TASK"):
            stage.connector_ready(runtime)

    def test_entrypoint_never_emits_private_settings(self):
        """CLIのplanは秘密の設定値やDocker接続を扱わない。"""
        with (
            patch.object(
                stage, "read_settings", return_value=synthetic_value()
            ),
            patch.object(
                sys,
                "argv",
                [
                    "cdc_infrastructure.py",
                    "--env-file",
                    "mock",
                    "--table-config",
                    "/example-tables",
                    "plan",
                ],
            ),
            patch.object(
                stage, "load_table_config", return_value=synthetic_table()
            ),
            patch.object(stage, "call") as command,
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(stage.main(), 0)
        command.assert_not_called()
        self.assertNotIn("example.invalid", output.getvalue())
        self.assertFalse(errors.getvalue())


class OperatorProofTests(unittest.TestCase):
    """配布物・topic名前・状態の見掛けだけで許可しない。"""

    def test_archived_images_remain_distinct_from_ci_and_raw_tags(self):
        """承認されたKafkaアーカイブから実効IDを限定する。"""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipt = root / "receipt.json"
            entries = {}
            for kind, digit in (("kafka", "a"),):
                archive = root / f"{kind}.tar"
                archive.touch(mode=0o600)
                entries[kind] = {
                    "path": str(archive),
                    "archive_sha256": "sha256:" + "c" * 64,
                    "manifest": "sha256:" + "d" * 64,
                    "config": "sha256:" + digit * 64,
                }
            receipt.write_text(json.dumps(entries))
            receipt.chmod(0o600)

            def expected_archive(path, digest, manifest, config):
                """Archivesの検証APIには合計三種類の承認値が必須。"""
                self.assertTrue(path.is_file())
                return "sha256:" + digest, manifest, config

            with patch.object(
                stage, "verify_archive", side_effect=expected_archive
            ) as checked:
                proof = stage.archive_selection(receipt)
                self.assertEqual(checked.call_count, 1)
            with (
                patch.object(
                    stage,
                    "verify_archive",
                    side_effect=stage.ImageError("BAD"),
                ),
                self.assertRaisesRegex(
                    stage.StageError, "OCI_ARCHIVE_NOT_VERIFIED"
                ),
            ):
                stage.archive_selection(receipt)

        values = synthetic_value()
        for kind in ("kafka",):
            key = kind.upper() + "_IMAGE"
            values[key] = (
                f"{stage.PREFIX}-{kind}:oci-{proof[key]['config'][7:]}"
            )
        self.assertEqual(
            stage.image_selection(values, {}, offline=proof), proof
        )
        with self.assertRaisesRegex(stage.StageError, "IMAGE_NOT_IMMUTABLE"):
            stage.image_selection(values, {})
        with self.assertRaisesRegex(
            stage.StageError, "OCI_AND_CI_MODE_CONFLICT"
        ):
            stage.image_selection(
                values,
                {
                    "CDC_INFRA_KAFKA_CI_IMAGE_CONFIG": proof["KAFKA_IMAGE"][
                        "config"
                    ]
                },
                offline=proof,
            )
        runtime = stage.Runtime(Path("/example-only"), values, offline=proof)

        def inspection(name, no_match=False):
            """コンテナdのIdがconfigと異なることをそのままモデル化。"""
            item = proof[name]
            manifest = item["manifest"] if not no_match else item["config"]
            return (
                0,
                "\n".join(
                    json.dumps(value)
                    for value in (
                        {
                            "mediaType": OCI_MANIFEST,
                            "digest": manifest,
                        },
                        manifest,
                        "linux",
                        "amd64",
                    )
                ),
                "",
            )

        calls = [inspection("KAFKA_IMAGE")]
        with patch.object(stage, "call", side_effect=calls) as inspect:
            runtime.preflight_local()
        self.assertEqual(inspect.call_count, 1)
        self.assertIn("linux/amd64", inspect.call_args.args[0])
        with patch.object(
            stage,
            "call",
            return_value=inspection("KAFKA_IMAGE", no_match=True),
        ):
            with self.assertRaisesRegex(
                stage.StageError, "LOADED_OCI_IMAGE_MISMATCH"
            ):
                runtime.preflight_local()

    def test_running_container_needs_selected_manifest_not_generic_id(self):
        """コンテナ自身の選択manifestで判定し、.Imageを代用しない。"""
        selected = "sha256:" + "c" * 64
        config = "sha256:" + "a" * 64
        values = synthetic_value()
        values["KAFKA_IMAGE"] = f"{stage.PREFIX}-kafka:oci-{config[7:]}"
        local = {
            "KAFKA_IMAGE": {"config": config, "manifest": selected},
        }
        runtime = stage.Runtime(Path("/example-only"), values, offline=local)
        descriptor = {
            "mediaType": OCI_MANIFEST,
            "digest": selected,
            "platform": {"os": "linux", "architecture": "amd64"},
        }

        def observed(image, manifest):
            """対象ラベルを持つ一コンテナの限定inspect出力。"""
            return (
                0,
                "\n".join(
                    json.dumps(value)
                    for value in (
                        True,
                        stage.PROJECT,
                        stage.BROKER,
                        values["KAFKA_IMAGE"],
                        image,
                        manifest,
                        None,
                        {stage.RESOURCE_PREFIX + "_broker": {}},
                        False,
                        [],
                    )
                ),
                "",
            )

        for image, reported, is_valid in (
            ("sha256:" + "d" * 64, descriptor, True),
            (selected, None, False),
            (selected, descriptor | {"digest": config}, False),
        ):
            with (
                patch.object(stage, "check_mounts"),
                patch.object(stage, "java_safe", return_value=True),
                patch.object(runtime, "execute", return_value=(0, "1000", "")),
                patch.object(
                    stage,
                    "call",
                    side_effect=[(0, "f" * 64, ""), observed(image, reported)],
                ),
            ):
                if is_valid:
                    runtime.container(stage.BROKER, "KAFKA_IMAGE", {"broker"})
                else:
                    with self.assertRaisesRegex(
                        stage.StageError, "RUNNING_LOCAL_MANIFEST_MISMATCH"
                    ):
                        runtime.container(
                            stage.BROKER, "KAFKA_IMAGE", {"broker"}
                        )

    def test_official_connect_only_checks_runtime_boundaries(self):
        """公式タグと隔離は必須。内部IDやJavaは合否に使わない。"""
        runtime = stage.Runtime(Path("/example-only"), synthetic_value())
        networks = {"broker", "sql_egress"}
        for image in (stage.CONNECT_IMAGE, "example.invalid/connect:same"):
            fields = (
                True,
                stage.PROJECT,
                stage.CONNECT,
                image,
                None,
                None,
                None,
                {f"{stage.RESOURCE_PREFIX}_{name}": {} for name in networks},
                False,
                [],
            )
            output = "\n".join(map(json.dumps, fields))
            with (
                self.subTest(image=image),
                patch.object(stage, "check_mounts"),
                patch.object(
                    stage,
                    "call",
                    side_effect=[(0, "f" * 64, ""), (0, output, "")],
                ) as commands,
                patch.object(
                    runtime, "execute", return_value=(0, "1001", "")
                ) as execute,
            ):
                if image == stage.CONNECT_IMAGE:
                    self.assertEqual(
                        runtime.container(
                            stage.CONNECT, "CONNECT_IMAGE", networks
                        ),
                        "f" * 64,
                    )
                    execute.assert_called_once_with(
                        stage.CONNECT, ["id", "-u"]
                    )
                else:
                    with self.assertRaisesRegex(
                        stage.StageError, "CONTAINER_BOUNDARY_MISMATCH"
                    ):
                        runtime.container(
                            stage.CONNECT, "CONNECT_IMAGE", networks
                        )
                    execute.assert_not_called()
                self.assertEqual(commands.call_count, 2)

    def test_connect_rest_checks_cluster_and_plugin_not_version(self):
        """想定クラスタとSQL Server sourceプラグインをRESTで要求する。"""
        runtime = Mock(values={"CLUSTER_ID": "cluster"})
        rest = {"kafka_cluster_id": "cluster", "version": "9.9"}
        plugin = {"class": stage.CONNECTOR_CLASS, "type": "source"}
        runtime.http.side_effect = [(200, rest), (200, [plugin])]
        self.assertTrue(stage.connect_ready(runtime))
        runtime.http.side_effect = [(200, rest), (200, [])]
        with self.assertRaisesRegex(
            stage.StageError, "SQLSERVER_PLUGIN_MISMATCH"
        ):
            stage.connect_ready(runtime)

    def test_exact_target_map_and_connect_retention_negative(self):
        """DB省略名・日数を継承したconfig topicは受理しない。"""
        layout = stage.configured_topic_layout(synthetic_table())
        self.assertEqual(
            layout.data, (f"{stage.PREFIX}.synthetic.selection.events",)
        )
        runtime = Mock()
        name = stage.PREFIX + "-connect-config"
        runtime.broker.side_effect = [
            (
                0,
                f"Topic: {name} PartitionCount: 1 ReplicationFactor: 1\n"
                f"Topic: {name} Partition: 0 Leader: 31 Replicas: 31 Isr: 31",
                "",
            ),
            (
                0,
                "cleanup.policy=compact\nretention.ms=604800000\n"
                "retention.bytes=-1",
                "",
            ),
        ]
        with self.assertRaisesRegex(
            stage.StageError, "TOPIC_SETTINGS_MISMATCH"
        ):
            stage.check_topic(runtime, name, stage.COMPACT)

    def test_lost_or_recreated_tracked_topic_and_regression_refused(self):
        """同名・同clusterでもIDの再生成と後退を成功と誤認しない。"""
        values = synthetic_value()
        names = stage.topic_contract(synthetic_table(), stage.LEGACY_NAMESPACE)
        current = {
            "cluster": values["CLUSTER_ID"],
            "topics": {key: f"{i:022}" for i, key in enumerate(names, 1)},
            "commit_lsn": "00000001:00000002:0001",
            "history_end": 2,
            "broker_state": {
                "history": {"high": 2, "sha256": "a" * 64},
                "offset": {"high": 1, "sha256": "b" * 64},
            },
        }
        self.assertIs(
            stage.validate_state(
                current, values, synthetic_table(), stage.LEGACY_NAMESPACE
            ),
            current,
        )
        with self.assertRaisesRegex(
            stage.StageError, "CONTINUITY_RECEIPT_INVALID"
        ):
            stage.validate_state(
                current | {"topics": {}},
                values,
                synthetic_table(),
                stage.LEGACY_NAMESPACE,
            )
        old = current | {"history_end": 1}
        stage.compare_state(old, current)
        with self.assertRaisesRegex(stage.StageError, "CDC_STATE_REGRESSED"):
            stage.compare_state(current, old)
        recreated = current | {
            "topics": current["topics"] | {next(iter(names)): "z" * 22}
        }
        with self.assertRaisesRegex(
            stage.StageError, "TOPIC_GENERATION_MISMATCH"
        ):
            stage.compare_state(current, recreated)

    def test_broker_only_restore_requires_exact_byte_evidence(self):
        """最新LSNの読み直し以前に、履歴と最後offsetの同一性を要求。"""
        runtime = Mock()
        runtime.compose = ["compose"]
        runtime.environment = {}
        saved = {
            "topics": {"synthetic": "same"},
            "broker_state": {"offset": "old"},
        }
        with (
            patch.object(stage, "call", return_value=(0, "", "")),
            patch.object(stage, "ensure_selected_topics") as topics,
            patch.object(
                stage,
                "broker_state",
                return_value=(saved["topics"], {"offset": "wrong"}),
            ),
            self.assertRaisesRegex(
                stage.StageError, "BROKER_ARCHIVED_STATE_MISMATCH"
            ),
        ):
            stage.require_safe_broker_restore(
                runtime, saved, synthetic_table()
            )
        topics.assert_called_once_with(
            runtime, synthetic_table(), initialize=False
        )
        with (
            patch.object(stage, "call", return_value=(0, "active", "")),
            patch.object(stage, "ensure_selected_topics") as untouched,
            self.assertRaisesRegex(
                stage.StageError, "CONNECT_MUST_NOT_BE_RUNNING"
            ),
        ):
            stage.require_safe_broker_restore(
                runtime, saved, synthetic_table()
            )
        untouched.assert_not_called()

    def test_check_requires_existing_receipt_before_any_runtime_call(self):
        """存在しない承認stateでrestoreを試みる前に止まる。"""
        with (
            patch.object(
                stage, "read_settings", return_value=synthetic_value()
            ),
            patch.object(stage, "Runtime") as runtime,
            patch.object(
                stage, "load_table_config", return_value=synthetic_table()
            ),
            patch.object(stage, "register") as register,
            patch.object(
                sys,
                "argv",
                [
                    "stage",
                    "--env-file",
                    "/example",
                    "--table-config",
                    "/example-tables",
                    "check-broker",
                ],
            ),
            redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(stage.main(), 1)
        self.assertEqual(
            error.getvalue().strip(), "CONTINUITY_RECEIPT_REQUIRED"
        )
        register.assert_not_called()
        runtime.return_value.broker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
