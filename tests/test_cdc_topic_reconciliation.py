"""テーブル追加で、不足データトピックだけを初期化する試験。"""

import sys
import unittest
from contextlib import nullcontext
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
            b'{"version":2,"database":"fixture","tables":['
            b'{"schema":"sample","table":"a","enabled":true,'
            b'"primary_key":["id"],"current_state":true,'
            b'"capture_generation":"capture-'
            + b"a" * 64
            + b'"},'
            + b'{"schema":"sample","table":"b","enabled":true,'
            b'"primary_key":["id"],"current_state":true,'
            b'"capture_generation":"capture-'
            + b"a" * 64
            + b'"}]}'
        )
        self.layout = cdc.configured_topic_layout(self.selection)

    def runtime(self, observed):
        """一覧を返す模擬Kafkaは作成だけを記録する。"""
        existing = set(observed)

        def broker(command, args):
            self.assertEqual(command, "topics")
            if args == ["--list"]:
                return 0, "\n".join(sorted(existing)) + "\n", ""
            self.assertEqual(
                args[:3], ["--create", "--if-not-exists", "--topic"]
            )
            existing.add(args[3])
            return 0, "", ""

        return SimpleNamespace(
            values={}, container=Mock(), broker=Mock(side_effect=broker)
        )

    def test_kafka_empty_list_initializes_all_topics(self):
        runtime = self.runtime(())
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic"),
        ):
            observed = cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        self.assertEqual(observed, self.layout.data)
        created = [
            call.args[1][3]
            for call in runtime.broker.call_args_list
            if call.args[1][0] == "--create"
        ]
        self.assertCountEqual(
            created, (*self.layout.infrastructure, *self.layout.data)
        )

    def test_data_without_internal_topics_never_initializes(self):
        runtime = self.runtime(self.layout.data)
        with (
            patch.object(cdc, "wait_until"),
            self.assertRaisesRegex(
                cdc.StageError, "^TOPICS_INCOMPLETE_NO_REPAIR "
            ),
        ):
            cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        runtime.broker.assert_called_once_with("topics", ["--list"])

    def test_first_list_rejects_invalid_lines_without_creates(self):
        for output in (
            " \n",
            "\n\n",
            "WARN private detail\n",
            "a\n\na\n",
            "a\na\n",
            "a\vb",
            "..\n",
        ):
            with self.subTest(output=repr(output)):
                runtime = self.runtime(())
                runtime.broker.side_effect = None
                runtime.broker.return_value = (0, output, "")
                with (
                    patch.object(cdc, "wait_until"),
                    self.assertRaisesRegex(
                        cdc.StageError, "^TOPIC_LIST_INVALID$"
                    ),
                ):
                    cdc.ensure_selected_topics(
                        runtime, self.selection, initialize=True
                    )
                runtime.broker.assert_called_once_with("topics", ["--list"])

    def test_stdout_formats_and_failed_empty_response(self):
        for output in ("", "\n", "\r\n"):
            runtime = self.runtime(())
            runtime.broker.side_effect = None
            runtime.broker.return_value = (0, output, "JVM notice")
            self.assertEqual(cdc.describe_selected_topics(runtime), set())
        runtime.broker.return_value = (0, "a\r\n__consumer_offsets\r\n", "")
        self.assertEqual(
            cdc.describe_selected_topics(runtime), {"a", "__consumer_offsets"}
        )
        runtime.broker.return_value = (1, "\n", "private error")
        with self.assertRaisesRegex(cdc.StageError, "^TOPIC_LIST_FAILED$"):
            cdc.describe_selected_topics(runtime)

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
                cdc.StageError, "^TOPICS_INCOMPLETE_NO_REPAIR .*missing_topics"
            ),
        ):
            cdc.ensure_selected_topics(
                runtime, self.selection, initialize=True
            )
        runtime.broker.assert_called_once_with("topics", ["--list"])
        check_topic.assert_not_called()


class BootstrapOrderingTest(unittest.TestCase):
    """初回構築順序と、異常時にConnectを起動しない境界を確かめる。"""

    def test_connect_is_started_only_after_precreation(self):
        events = []
        runtime = Mock()
        runtime.values = {}
        runtime.compose_start.side_effect = events.append
        # stdoutは空bytesではなく、Kafka 4.3.2が出す空行。
        runtime.broker.return_value = (0, "\n", "")
        runtime.require_bootstrap_worker_absent.side_effect = lambda: (
            events.append("connect-absent")
        )
        selection = object()
        receipt = Path("/fixture/continuity.json")
        runtime.require_fresh_compose_scope.side_effect = lambda: (
            events.append("scope")
        )
        with (
            patch.object(cdc, "require_new_state_receipt"),
            patch.object(
                cdc, "bootstrap_scope_lock", return_value=nullcontext()
            ),
            patch.object(
                cdc, "runtime_state", return_value={"verified": True}
            ),
            patch.object(
                cdc,
                "output_state",
                side_effect=lambda *_a, **_kw: events.append("record"),
            ) as record,
            patch.object(
                cdc,
                "wait_until",
                side_effect=lambda fn, message: (
                    fn()
                    if "STATE_NOT_CAPTURED" in message
                    else events.append("ready")
                ),
            ),
            patch.object(
                cdc,
                "ensure_selected_topics",
                side_effect=lambda *_a, **_kw: events.append("topics"),
            ) as topics,
            patch.object(
                cdc,
                "register",
                side_effect=lambda *_a, **_kw: events.append("register"),
            ) as register,
        ):
            cdc.bootstrap_new_cdc(runtime, selection, receipt)
        self.assertEqual(
            events,
            [
                "scope",
                "connect-absent",
                "scope",
                cdc.BROKER,
                "ready",
                "topics",
                "connect-absent",
                cdc.CONNECT,
                "register",
                "record",
            ],
        )
        record.assert_called_once_with(
            receipt, {"verified": True}, max_bytes=512 * 1024
        )
        topics.assert_called_once_with(runtime, selection, initialize=True)
        register.assert_called_once_with(
            runtime, create=True, selection=selection
        )

    def test_precreation_failure_never_starts_connect(self):
        runtime = Mock()
        runtime.values = {}
        with (
            patch.object(cdc, "require_new_state_receipt"),
            patch.object(
                cdc, "bootstrap_scope_lock", return_value=nullcontext()
            ),
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "describe_selected_topics", return_value=set()),
            patch.object(
                cdc,
                "ensure_selected_topics",
                side_effect=cdc.StageError("TOPIC_CREATE_FAILED"),
            ),
            patch.object(cdc, "register") as register,
            self.assertRaisesRegex(cdc.StageError, "TOPIC_CREATE_FAILED"),
        ):
            cdc.bootstrap_new_cdc(
                runtime, object(), Path("/fixture/continuity.json")
            )
        runtime.compose_start.assert_called_once_with(cdc.BROKER)
        register.assert_not_called()

    def test_auto_creation_cannot_skip_precreation(self):
        runtime = Mock()
        runtime.values = {cdc.AUTO_TOPIC_KEY: "true"}
        with self.assertRaisesRegex(
            cdc.StageError, "REQUIRES_TOPIC_PRECREATION"
        ):
            cdc.bootstrap_new_cdc(
                runtime, object(), Path("/fixture/continuity.json")
            )
        runtime.compose_start.assert_not_called()

    def test_existing_compose_resources_refuse_before_start(self):
        """競合資源を停止や再作成せずブートストラップを止める。"""
        runtime = Mock()
        runtime.values = {}
        runtime.require_fresh_compose_scope.side_effect = cdc.StageError(
            "CDC_BOOTSTRAP_RESOURCE_ALREADY_EXISTS"
        )
        with (
            patch.object(cdc, "require_new_state_receipt"),
            patch.object(
                cdc, "bootstrap_scope_lock", return_value=nullcontext()
            ),
            self.assertRaisesRegex(cdc.StageError, "RESOURCE_ALREADY_EXISTS"),
        ):
            cdc.bootstrap_new_cdc(
                runtime, object(), Path("/fixture/continuity.json")
            )
        runtime.compose_start.assert_not_called()

    def test_uncaptured_state_is_not_success(self):
        """LSNが未確定であれば、別途capture-stateが必要と表示する。"""
        runtime = Mock()
        selection = object()
        wait_until = cdc.wait_until
        with (
            patch.object(
                cdc,
                "wait_until",
                side_effect=lambda check, message: (
                    wait_until(check, message, seconds=0)
                    if "STATE_NOT_CAPTURED" in message
                    else None
                ),
            ),
            patch.object(cdc, "describe_selected_topics", return_value=set()),
            patch.object(cdc, "ensure_selected_topics"),
            patch.object(cdc, "register"),
            patch.object(
                cdc,
                "runtime_state",
                side_effect=cdc.BootstrapStatePending("OFFSET_STATE_PENDING"),
            ),
            patch.object(cdc, "output_state") as output,
            self.assertRaisesRegex(
                cdc.StageError, "CDC_BOOTSTRAP_STATE_NOT_CAPTURED"
            ),
        ):
            cdc._bootstrap_and_record(
                runtime, selection, Path("/fixture/continuity.json")
            )
        output.assert_not_called()

    def test_wrong_state_partition_never_retries_or_writes(self):
        """継続性の内容エラーは準備待ちとして扱わない。"""
        runtime = Mock()
        selection = object()
        with (
            patch.object(cdc, "describe_selected_topics", return_value=set()),
            patch.object(cdc, "broker_ready", return_value=True),
            patch.object(cdc, "ensure_selected_topics"),
            patch.object(cdc, "register"),
            patch.object(
                cdc,
                "runtime_state",
                side_effect=cdc.StageError("OFFSET_STATE_UNVERIFIED"),
            ) as verify,
            patch.object(cdc, "output_state") as output,
            self.assertRaisesRegex(
                cdc.StageError, "^OFFSET_STATE_UNVERIFIED$"
            ),
        ):
            cdc._bootstrap_and_record(
                runtime, selection, Path("/fixture/continuity.json")
            )
        verify.assert_called_once_with(runtime, selection, allow_pending=True)
        output.assert_not_called()

    def test_unlabeled_exact_network_collision_is_rejected(self):
        """Composeラベルのない同名brokerネットワークも再利用しない。"""
        runtime = SimpleNamespace(
            namespace=SimpleNamespace(
                compose_project="new-fixture", resource_prefix="fresh"
            ),
            docker=["docker", "--context", "default"],
            environment={},
        )
        replies = [
            (0, "", ""),
            (0, "", ""),
            (0, "fresh_other_broker\nfresh_broker\n", ""),
        ]
        with (
            patch.object(cdc, "call", side_effect=replies) as invoke,
            self.assertRaisesRegex(cdc.StageError, "RESOURCE_ALREADY_EXISTS"),
        ):
            cdc.Runtime.require_fresh_compose_scope(runtime)
        self.assertEqual(invoke.call_count, 3)
        self.assertIn("--all", invoke.call_args_list[0].args[0])
        self.assertIn(
            "label=com.docker.compose.project=new-fixture",
            invoke.call_args_list[0].args[0],
        )
