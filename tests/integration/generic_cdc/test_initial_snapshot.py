"""初回スナップショットのRaw/Bronzeと実制御点の判定を検査する。"""

import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from commit_readback import verify_initial_snapshot
from trino_readback import ReadbackError, assert_snapshot


class InitialSnapshotTest(unittest.TestCase):
    def test_exact_raw_and_bronze_proof(self):
        trino = Mock()
        trino.query.side_effect = [
            [
                [f"p.cdc_generic_fixture.fresh.{name}", 0, i]
                for name, offsets in (
                    ("alerts", (0,)),
                    ("channels", (0, 1)),
                    ("meters", (0, 1)),
                )
                for i in offsets
            ],
            [["alerts", 1, 0], ["channels", 2, 2], ["meters", 2, 2]],
            [[True]],
            [
                ["alerts", None, None, "初期警報"],
                ["channels", "101", "1", "CH1"],
                ["channels", "101", "2", "CH2"],
                ["meters", "101", None, "初回"],
                ["meters", "102", None, "後で削除"],
            ],
            [[0]],
        ]
        assert_snapshot(trino, "p", "isolated", 10**16)
        sql = [call.args[0] for call in trino.query.call_args_list]
        self.assertIn("_raw_cdc.delivery_history", sql[0])
        self.assertIn("operation='r'", sql[1])
        self.assertIn("operation='r'", sql[3])

    def test_stream_has_no_snapshot_proof_without_exact_raw_coordinates(self):
        trino = Mock()
        trino.query.return_value = [["unexpected-topic", 0, 9]]
        with (
            patch("trino_readback.time.monotonic", side_effect=[0, 10, 10]),
            patch("trino_readback.time.sleep"),
            self.assertRaisesRegex(ReadbackError, "ROWS_NOT_YET_EXPECTED"),
        ):
            assert_snapshot(trino, "p", "isolated", 5)

    def test_kafka_and_postgres_match_last_snapshot_event_per_table(self):
        with (
            patch("commit_readback.observe") as observe,
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            observe.side_effect = [
                [0, count, count, count - 1, "kafka_committed"]
                for count in (1, 2, 2)
            ]
            verify_initial_snapshot("p")
        self.assertEqual(
            [call.args for call in observe.call_args_list],
            [("p", 0, "alerts"), ("p", 1, "channels"), ("p", 1, "meters")],
        )
        self.assertIn(
            "GENERIC_CDC_INITIAL_CHECKPOINTS_VERIFIED", out.getvalue()
        )

    def test_control_without_exact_kafka_commit_is_not_success(self):
        with (
            patch("commit_readback.observe") as observe,
            patch("commit_readback.time.monotonic", side_effect=[0, 1, 101]),
            patch("commit_readback.time.sleep"),
            contextlib.redirect_stdout(io.StringIO()) as out,
            self.assertRaisesRegex(ValueError, "CHECKPOINTS_UNVERIFIED"),
        ):
            observe.side_effect = [
                [0, 1, 1, 0, "kafka_committed"],
                [0, 2, 1, 1, "checkpointed"],
                [0, 2, 2, 1, "kafka_committed"],
            ]
            verify_initial_snapshot("p")
        self.assertEqual(out.getvalue(), "")
