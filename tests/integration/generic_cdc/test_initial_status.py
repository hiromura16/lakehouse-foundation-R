"""初回接続探針は合格を推定せず、応答の秘密も公開しない。"""

import io
import unittest
from unittest.mock import Mock

from initial_status import (
    classify,
    connect_plugin,
    connect_status,
    exact_offset,
    native_summary,
    offset_fingerprint,
    runtime_evidence,
    version_evidence,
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

    def test_connect_plugin_does_not_pin_version(self):
        plugin = {
            "class": "io.debezium.connector.sqlserver.SqlServerConnector",
            "type": "source",
        }
        self.assertEqual(connect_plugin([plugin]), plugin)
        for bad in ([], [plugin, plugin], [{**plugin, "type": "sink"}]):
            self.assertIsNone(connect_plugin(bad))

    def test_runtime_evidence_is_optional_and_filtered(self):
        self.assertEqual(
            runtime_evidence("connect-worker", '{"version":"4.3.0"}'),
            {"WORKER": "4.3.0"},
        )
        self.assertEqual(
            runtime_evidence("connect-worker", "private"),
            {"WORKER": "UNAVAILABLE"},
        )
        self.assertEqual(
            runtime_evidence("connect-java", "(build 25.0.5+1-LTS)"),
            {"JAVA": "25.0.5+1-LTS"},
        )
        self.assertEqual(version_evidence("1.2-private"), "UNAVAILABLE")
        self.assertEqual(
            runtime_evidence("connect-image", '{"image_id":"private"}'),
            {"ENGINE_IMAGE_ID": "UNAVAILABLE", "REPO_DIGEST": "UNAVAILABLE"},
        )

    def test_offset_fingerprint_requires_positive_position(self):
        row = {
            "partition": {"server": "synthetic"},
            "offset": {"commit_lsn": "00ff:0022:0001"},
        }
        first = offset_fingerprint({"offsets": [row]})
        self.assertRegex(first, r"^[a-f0-9]{64}$")
        self.assertIsNone(offset_fingerprint({"offsets": []}))
        self.assertIsNone(offset_fingerprint({"offsets": [row, row]}))
        row["offset"]["commit_lsn"] = "00:00:00"
        self.assertIsNone(offset_fingerprint({"offsets": [row]}))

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
