"""環境別の CDC 論理名と、名前から導く topic 契約の単体試験。"""

import hashlib
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from scripts.cdc_namespace_config import (
    DEFAULT_NAMESPACE,
    MAX_NAMESPACE_BYTES,
    NamespaceConfigError,
    load_namespace_config,
    parse_namespace_config,
)

EXAMPLE = (
    Path(__file__).resolve().parents[1]
    / "infra/cdc-infrastructure/config"
    / "examples"
    / "cdc-namespace-example.json"
)


def settings(**overrides: object) -> bytes:
    """合成サンプルに任意の上書きを加えて設定データを作る。"""
    payload = json.loads(EXAMPLE.read_bytes())
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


class NamespaceConfigTests(unittest.TestCase):
    """名前、衝突、厳格な JSON および経路の検証を行う。"""

    def assert_config_error(self, code, reader, *args):
        """エラーコードに入力内容やローカルパスが含まれない。"""
        with self.assertRaises(NamespaceConfigError) as error:
            reader(*args)
        self.assertEqual(error.exception.code, code)
        self.assertEqual(str(error.exception), code)

    def test_example_matches_defaults_with_source_receipt(self):
        """例と安全な既定値は一致し、ファイル原本の SHA-256 を返す。"""
        configured = load_namespace_config(EXAMPLE)
        self.assertEqual(replace(configured, sha256=None), DEFAULT_NAMESPACE)
        self.assertEqual(
            configured.sha256, hashlib.sha256(EXAMPLE.read_bytes()).hexdigest()
        )
        self.assertEqual(
            configured.infrastructure_topics,
            (
                "foundation-r-cdc-connect-config",
                "foundation-r-cdc-connect-offset",
                "foundation-r-cdc-connect-status",
                "foundation-r-cdc-schema-history",
            ),
        )

    def test_explicit_second_scope_has_distinct_names_and_stable_topics(self):
        """別名の環境でも表名から決定的に data topic を生成する。"""
        config = parse_namespace_config(
            settings(
                compose_project="company-lab_2",
                connector_name="ingest-local",
                connect_group="lab2.group",
                config_topic="lab2-config",
                offset_topic="lab2-offset",
                status_topic="lab2-status",
                history_topic="lab2-history",
                data_prefix="capture.v2",
                broker_alias="lab2-broker",
            )
        )
        self.assertEqual(config.compose_project, "company-lab_2")
        self.assertEqual(config.broker_alias, "lab2-broker")
        self.assertEqual(
            config.expected_data_topics(
                "factory", (("staging", "events"), ("dbo", "inventory"))
            ),
            (
                "capture.v2.factory.dbo.inventory",
                "capture.v2.factory.staging.events",
            ),
        )
        self.assert_config_error(
            "CDC_DATA_TOPIC_INVALID_SOURCE",
            config.data_topic,
            "bad db",
            "a",
            "b",
        )
        self.assert_config_error(
            "CDC_DATA_TOPIC_TOO_LONG",
            config.data_topic,
            "x" * 128,
            "y" * 128,
            "z",
        )

    def test_collisions_across_and_within_namespaces(self):
        """Kafka が同一メトリクス名と扱う衝突も設定時に拒否する。"""
        for overrides in (
            {"config_topic": "same", "offset_topic": "same"},
            {"config_topic": "same.name", "offset_topic": "same_name"},
            {"history_topic": "foundation-r-cdc.db.dbo.orders"},
            {"history_topic": "foundation-r-cdc_db_dbo_orders"},
        ):
            with self.subTest(overrides=overrides):
                self.assert_config_error(
                    "CDC_NAMESPACE_TOPIC_COLLISION",
                    parse_namespace_config,
                    settings(**overrides),
                )
        self.assert_config_error(
            "CDC_DATA_TOPIC_COLLISION",
            DEFAULT_NAMESPACE.expected_data_topics,
            "factory",
            (("a_b", "c"), ("a", "b_c")),
        )
        self.assert_config_error(
            "CDC_DATA_TOPIC_COLLISION",
            DEFAULT_NAMESPACE.expected_data_topics,
            "factory",
            (("dbo", "events"), ("dbo", "events")),
        )

    def test_invalid_names_are_not_rendered(self):
        """環境変数展開や REST パス混入を防ぎ、予約済み alias を守る。"""
        for key, bad, code in (
            ("compose_project", "Major", "INVALID_COMPOSE_PROJECT"),
            ("compose_project", "local\n", "INVALID_COMPOSE_PROJECT"),
            ("connector_name", "a/b", "INVALID_CONNECTOR_NAME"),
            ("connect_group", "..", "INVALID_CONNECT_GROUP"),
            ("config_topic", "bad topic", "INVALID_TOPIC"),
            ("offset_topic", "__consumer_offsets", "INVALID_TOPIC"),
            ("history_topic", "$EXPAND", "INVALID_TOPIC"),
            ("data_prefix", ".abs", "INVALID_DATA_PREFIX"),
            ("broker_alias", "localhost", "INVALID_BROKER_ALIAS"),
            (
                "broker_alias",
                "cdc-infrastructure-connect",
                "INVALID_BROKER_ALIAS",
            ),
            ("broker_alias", "broker:9092", "INVALID_BROKER_ALIAS"),
            ("broker_alias", "a" * 64, "INVALID_BROKER_ALIAS"),
        ):
            with self.subTest(key=key, code=code):
                self.assert_config_error(
                    f"CDC_NAMESPACE_{code}",
                    parse_namespace_config,
                    settings(**{key: bad}),
                )

    def test_effective_identity_excludes_file_formatting(self):
        """設定の順序だけでは復旧の対象を変えない。"""
        raw = settings()
        first = parse_namespace_config(raw)
        second = parse_namespace_config(
            json.dumps(json.loads(raw), indent=4, sort_keys=False).encode()
        )
        self.assertNotEqual(first.sha256, second.sha256)
        self.assertEqual(first.effective_sha256, second.effective_sha256)
        third = parse_namespace_config(settings(resource_prefix="isolated"))
        self.assertNotEqual(first.effective_sha256, third.effective_sha256)

    def test_file_settings_do_not_fall_back_when_incomplete(self):
        """省略を許すのは broker_alias だけで、ほかは必須とする。"""
        payload = json.loads(settings())
        del payload["broker_alias"]
        config = parse_namespace_config(json.dumps(payload).encode())
        self.assertEqual(config.broker_alias, DEFAULT_NAMESPACE.broker_alias)
        del payload["compose_project"]
        self.assert_config_error(
            "CDC_NAMESPACE_INVALID_KEYS",
            parse_namespace_config,
            json.dumps(payload).encode(),
        )
        self.assert_config_error(
            "CDC_NAMESPACE_INVALID_KEYS",
            parse_namespace_config,
            settings(password="must-not-escape"),
        )
        for version in (2, True, "1", 1.0, None):
            self.assert_config_error(
                "CDC_NAMESPACE_UNSUPPORTED_VERSION",
                parse_namespace_config,
                settings(version=version),
            )

    def test_rejects_duplicate_keys_and_bounded_json(self):
        """壊れた UTF-8 と JSON、重複キーや容量超過を安全に拒否する。"""
        self.assert_config_error(
            "CDC_NAMESPACE_DUPLICATE_KEY",
            parse_namespace_config,
            b'{"version":1,"version":1}',
        )
        for data in (b"{invalid", bytes([0xFF]), b"[" * 5000):
            self.assert_config_error(
                "CDC_NAMESPACE_INVALID_JSON", parse_namespace_config, data
            )
        self.assert_config_error(
            "CDC_NAMESPACE_TOO_LARGE",
            parse_namespace_config,
            b" " * (MAX_NAMESPACE_BYTES + 1),
        )

    def test_capacity_changes_do_not_rebind_existing_state(self):
        """配備先の容量に合わせても、同じ名前空間の証跡を維持する。"""
        baseline = parse_namespace_config(settings())
        configured = parse_namespace_config(
            settings(broker_cpu_millis=1500, log_files=4)
        )
        self.assertEqual(
            configured.effective_sha256, baseline.effective_sha256
        )
        self.assertEqual(configured.broker_cpu_millis, 1500)
        self.assert_config_error(
            "CDC_NAMESPACE_HEAP_OUTSIDE_MEMORY",
            parse_namespace_config,
            settings(connect_memory_mib=512),
        )

    def test_load_rejects_links_and_path_shape(self):
        """共有 reader がリンク・FIFO・不正な経路を拒否する。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "config.json"
            path.write_bytes(settings())
            self.assertIsNotNone(load_namespace_config(path).sha256)
            symlink = root / "link.json"
            symlink.symlink_to(path)
            directory_link = root / "directory-link"
            directory_link.symlink_to(root, target_is_directory=True)
            for link in (symlink, directory_link / path.name):
                self.assert_config_error(
                    "CDC_NAMESPACE_UNREADABLE", load_namespace_config, link
                )
            fifo = root / "pipe"
            os.mkfifo(fifo)
            for special in (root, fifo):
                self.assert_config_error(
                    "CDC_NAMESPACE_NOT_REGULAR", load_namespace_config, special
                )
            for invalid in (
                Path("relative"),
                root / ".." / path.name,
                root / ("x" * 256),
                root / "invalid\0suffix",
            ):
                self.assert_config_error(
                    "CDC_NAMESPACE_PATH_INVALID",
                    load_namespace_config,
                    invalid,
                )
            path.write_bytes(b" " * (MAX_NAMESPACE_BYTES + 1))
            self.assert_config_error(
                "CDC_NAMESPACE_TOO_LARGE", load_namespace_config, path
            )
