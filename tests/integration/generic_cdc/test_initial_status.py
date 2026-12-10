"""初回接続探針は合格を推定せず、応答の秘密も公開しない。"""

import io
import json
import unittest
from unittest.mock import Mock

from initial_status import (
    classify,
    connect_runtime,
    connect_status,
    exact_offset,
    native_summary,
)
from trino_readback import MissingIceberg, ReadbackError, Trino


class InitialStatusTest(unittest.TestCase):
    """接続先の実通信はHosted側に残し、安全な判定だけ単体で検査。"""

    def test_only_one_running_connector_and_task_pass(self):
        connector = {"state": "RUNNING"}
        for tasks in (
            [],
            [{"state": "FAILED"}],
            [{"state": "RUNNING"}, {"state": "RUNNING"}],
        ):
            with self.subTest(tasks=tasks):
                self.assertFalse(
                    connect_status({"connector": connector, "tasks": tasks})[0]
                )
        self.assertTrue(
            connect_status(
                {
                    "connector": connector,
                    "tasks": [{"state": "RUNNING"}],
                }
            )[0]
        )

    def test_connect_trace_and_custom_state_never_escape(self):
        ready, safe = connect_status(
            {
                "connector": {"state": "secret-not-in-log"},
                "tasks": [{"state": "FAILED", "trace": "login failed; p@ss!"}],
            }
        )
        self.assertFalse(ready)
        self.assertEqual(
            safe, "connector=UNKNOWN task=FAILED reason=SQL_LOGIN"
        )
        self.assertEqual(classify("unknown credential p@ss!"), "UNKNOWN")

    def test_connect_runtime_is_pinned_and_never_echoes_payload_fields(self):
        release = "3.6.4.Final"
        java_version = ".".join(("21", "0", "13", "1"))
        java_tag = f"{java_version}_2-jre-ubi9-minimal"
        worker = {"version": "4.3.0", "custom": "must not escape"}
        self.assertEqual(
            connect_runtime(
                "connect-worker", json.dumps(worker), release, java_tag
            ),
            ("WORKER", "4.3.0"),
        )
        self.assertIsNone(
            connect_runtime(
                "connect-worker", json.dumps(worker), "3.7.1.Final", java_tag
            )
        )
        plugin = {
            "class": "io.debezium.connector.sqlserver.SqlServerConnector",
            "type": "source",
            "version": release,
            "custom": "must not escape",
        }
        self.assertEqual(
            connect_runtime(
                "connect-plugin", json.dumps([plugin]), release, java_tag
            ),
            ("SQLSERVER_PLUGIN", release),
        )
        for bad in ([], [plugin, plugin], [{**plugin, "type": "sink"}]):
            self.assertIsNone(
                connect_runtime(
                    "connect-plugin", json.dumps(bad), release, java_tag
                )
            )
        java = (
            f'openjdk version "{java_version}" 2026-04-21 LTS\n'
            "OpenJDK Runtime Environment Temurin"
            f" (build {java_version}+2-LTS)\n"
            f"OpenJDK 64-Bit Server VM (build {java_version}+2-LTS)\n"
        )
        self.assertEqual(
            connect_runtime("connect-java", java, release, java_tag),
            ("JAVA", f"{java_version}+2"),
        )
        self.assertIsNone(
            connect_runtime(
                "connect-java", java.replace("+2", "+3"), release, java_tag
            )
        )

    def test_kafka_requires_exact_topic_partition_and_count(self):
        topic = "synthetic.fresh.meters"
        self.assertTrue(exact_offset(f"{topic}:0:2\n", topic, 2))
        for bad in (
            "other:0:2\n",
            f"{topic}:1:2\n",
            f"{topic}:0:3\n",
            f"{topic}:0:2\n{topic}:1:0\n",
        ):
            with self.subTest(bad=bad):
                self.assertFalse(exact_offset(bad, topic, 2))

    def test_native_summary_only_reconstructs_public_fields(self):
        raw = """some raw text actor=sekrit
{"event":"cdc.runtime_stopped","code":"CONTROL_DB_UNAVAILABLE"}
{"event":"cdc.runtime_stopped","code":"PASSWORD_VALUE"}
{"event":"fake","code":"CONTROL_DB_UNAVAILABLE"}
{"event":"cdc.batch_stopped","code":"CDC_LSN_REGRESSION","stage":"polled"}
{"event":"cdc.batch_stopped","code":"CDC_LSN_REGRESSION","stage":"PASSWORD"}
{"event":"cdc.runtime_stopped","code":"CONTROL_DB_UNAVAILABLE","raw":"bad"}
"""
        self.assertEqual(
            native_summary(raw),
            [
                "runtime-stopped code=CONTROL_DB_UNAVAILABLE",
                "batch-stopped code=CDC_LSN_REGRESSION stage=polled",
            ],
        )
        self.assertEqual(
            native_summary('{"owner":"secret"}'), ["NO_APPROVED_STOP_EVENT"]
        )

    def test_trino_missing_table_is_not_generic_server_error(self):
        for error_name, want in (
            ("TABLE_NOT_FOUND", MissingIceberg),
            ("SCHEMA_NOT_FOUND", MissingIceberg),
            ("unknown-credential", ReadbackError),
        ):
            with self.subTest(error_name=error_name):
                trino = Trino("http://127.0.0.1:18120")
                trino.opener = Mock()
                trino.opener.open.return_value = io.BytesIO(
                    (
                        '{"error":{"errorName":"'
                        + error_name
                        + '","errorCode":1,"message":"secret"}}'
                    ).encode()
                )
                with self.assertRaises(want) as captured:
                    trino.query("SELECT 1")
                self.assertEqual(type(captured.exception), want)
                self.assertNotIn("secret", str(captured.exception))
