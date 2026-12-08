"""初回接続探針は合格を推定せず、応答の秘密も公開しない。"""

import unittest

from initial_status import classify, connect_status, exact_offset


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
