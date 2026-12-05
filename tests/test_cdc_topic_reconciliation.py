"""テーブル追加で、不足データトピックだけを初期化する試験。"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cdc_infrastructure as cdc  # noqa: E402
from cdc_table_config import parse_table_config  # noqa: E402


class TopicReconciliationTest(unittest.TestCase):
    """外部プロセスを使わず競合・部分消失・明示初期化を試す。"""

    def setUp(self):
        self.selection = parse_table_config(
            b'{"version":1,"database":"fixture","tables":['
            b'{"schema":"sample","table":"a","enabled":true},'
            b'{"schema":"sample","table":"b","enabled":true}]}'
        )
        self.layout = cdc.configured_topic_layout(self.selection)

    def runtime(self, observed):
        """一覧を返す模擬Kafkaは作成だけを記録する。"""
        existing = set(observed)

        def broker(command, args):
            self.assertEqual(command, "topics")
            if args == ["--list"]:
                return 0, "\n".join(sorted(existing)), ""
            self.assertEqual(
                args[:3], ["--create", "--if-not-exists", "--topic"]
            )
            existing.add(args[3])
            return 0, "", ""

        return SimpleNamespace(
            values={}, container=Mock(), broker=Mock(side_effect=broker)
        )

    def test_adding_table_does_not_recreate_existing_topics(self):
        first, second = self.layout.data
        runtime = self.runtime(
            (*self.layout.infrastructure, first, "unrelated")
        )
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic") as check_topic,
            patch.object(
                cdc, "existing_selection_ids", return_value={first: "id"}
            ),
            patch.object(
                cdc, "selected_topic_ids", return_value={first: "id"}
            ),
        ):
            found = cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        self.assertEqual(found, (first, second))
        self.assertEqual(check_topic.call_count, 6)
        create = [
            call.args[1][3]
            for call in runtime.broker.call_args_list
            if call.args[1][0] == "--create"
        ]
        self.assertEqual(create, [second])

    def test_observation_does_not_create_a_missing_topic(self):
        runtime = self.runtime(self.layout.infrastructure)
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic"),
            self.assertRaisesRegex(cdc.StageError, "^TOPIC_MISSING$"),
        ):
            cdc.ensure_selected_topics(
                runtime, self.selection, initialize=False
            )
        runtime.broker.assert_called_once_with("topics", ["--list"])

    def test_connect_auto_mode_does_not_create_missing_data_topics(self):
        runtime = self.runtime(self.layout.infrastructure)
        runtime.values = {cdc.AUTO_TOPIC_KEY: "true"}
        runtime.verify_topic_creation_mode = Mock()
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic"),
        ):
            observed = cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        self.assertEqual(observed, ())
        self.assertEqual(
            [call.args[1] for call in runtime.broker.call_args_list],
            [["--list"], ["--list"]],
        )
        runtime.verify_topic_creation_mode.assert_called_once()

    def test_existing_selected_topic_loss_never_recreates_it(self):
        runtime = self.runtime(self.layout.infrastructure)
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic"),
            patch.object(
                cdc,
                "existing_selection_ids",
                side_effect=cdc.StageError("CDC_EXISTING_DATA_TOPIC_MISSING"),
            ),
            self.assertRaisesRegex(
                cdc.StageError, "^CDC_EXISTING_DATA_TOPIC_MISSING$"
            ),
        ):
            cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        runtime.broker.assert_called_once_with("topics", ["--list"])

    def test_no_repair_when_internal_history_partly_missing(self):
        runtime = self.runtime(self.layout.infrastructure[:-1])
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic") as check_topic,
            self.assertRaisesRegex(
                cdc.StageError, "^TOPICS_INCOMPLETE_NO_REPAIR$"
            ),
        ):
            cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        runtime.broker.assert_called_once_with("topics", ["--list"])
        check_topic.assert_not_called()
