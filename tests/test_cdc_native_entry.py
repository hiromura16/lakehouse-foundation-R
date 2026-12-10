"""汎用CDC実行入口の配線・選択を、外部接続なしで検証する。"""

import contextlib
import io
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from native import cdc

PREFIX = "foundation-r-cdc-isolated"
CONTROL = {
    "host": "catalog-db",
    "port": 5432,
    "password_file": "/run/cdc/control-db-password",
}


def runtime_settings():
    """本体の機密値を持たない、合成環境用のモデルを作る。"""
    return {
        "source": {
            "topic_prefix": PREFIX,
            "group_id": PREFIX + "-generic-consumer",
            "iceberg_namespace": "isolated_proof",
            "poll_seconds": 1,
            "batch_size": 10,
        },
        "kafka": {
            "bootstrap.servers": "broker.example.invalid:9092",
            "security.protocol": "SSL",
        },
        "control": CONTROL.copy(),
    }


class RuntimeEntryTest(unittest.TestCase):
    """実設定の組み立てからランタイムの引数までを照合する。"""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.settings_path = self.root / "settings.json"
        self.tables_path = self.root / "generic-cdc-tables.json"
        self.settings_path.touch(mode=0o600)

    def test_entry_uses_generic_selection_without_substituting_source(self):
        """無効行を渡さず、Kafka名とSQL Server名は区別する。"""
        self.settings_path.write_text(json.dumps(runtime_settings()))
        self.tables_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "source": {"database": "試験 DB"},
                    "tables": [
                        {
                            "schema": "受注",
                            "table": "明細",
                            "enabled": True,
                            "primary_key": ["注文", "line"],
                            "current_state": True,
                            "capture_generation": "capture-" + "a" * 64,
                        },
                        {
                            "schema": "監視",
                            "table": "予定",
                            "enabled": False,
                            "primary_key": [],
                            "current_state": False,
                            "capture_generation": "capture-" + "b" * 64,
                        },
                    ],
                }
            )
        )
        start = Mock()
        connect = Mock()
        store = Mock(return_value=object())
        catalog = object()
        modules = {
            "infra.cdc.generic_contract": SimpleNamespace(
                Source=SimpleNamespace
            ),
            "infra.cdc.generic_runtime": SimpleNamespace(run=start),
            "infra.cdc_control.config": SimpleNamespace(
                ControlSettings=SimpleNamespace(
                    from_mapping=Mock(
                        return_value=SimpleNamespace(connect=connect)
                    )
                )
            ),
            "infra.cdc_control.store": SimpleNamespace(
                PostgresControlStore=store
            ),
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(cdc, "SETTINGS", self.settings_path),
            patch.object(cdc, "TABLES", self.tables_path),
            patch.object(cdc, "configure_diagnostics"),
            patch.object(cdc, "open_catalog", return_value=catalog),
        ):
            cdc.main()
        store.assert_called_once_with(connect=connect)
        connect.assert_not_called()
        start.assert_called_once()
        (selected,) = start.call_args.kwargs["sources"]
        self.assertEqual(selected.database, "試験 DB")
        self.assertEqual(selected.primary_key, ("注文", "line"))
        self.assertEqual(selected.topic, PREFIX + ".___DB.__.__")
        self.assertEqual(
            start.call_args.kwargs["group_id"], PREFIX + "-generic-consumer"
        )
        self.assertIs(start.call_args.kwargs["catalog"], catalog)

    def test_rejects_invalid_transport_before_reading_source(self):
        """auto commit差し替え、既存group、他サービス秘密を拒否する。"""
        for section, key, val in (
            ("source", "group_id", "old-group"),
            ("kafka", "enable.auto.commit", "true"),
            ("control", "password_file", "/other/credential"),
        ):
            with self.subTest(section=section, key=key):
                doc = runtime_settings()
                doc[section][key] = val
                self.settings_path.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "^CDC_"):
                    cdc.settings(self.settings_path)

    def test_secret_settings_require_owner_mode(self):
        """既存の資格情報が他ユーザーに読める場合に起動しない。"""
        self.settings_path.write_text(json.dumps(runtime_settings()))
        self.settings_path.chmod(0o640)
        with self.assertRaisesRegex(
            ValueError, "^CDC_SETTINGS_UNTRUSTED_FILE$"
        ):
            cdc.settings(self.settings_path)

    def test_plaintext_requires_explicit_isolation(self):
        """合成用例外を黙って有効化しない。"""
        doc = runtime_settings()
        doc["kafka"]["security.protocol"] = "PLAINTEXT"
        self.settings_path.write_text(json.dumps(doc))
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(
                ValueError, "^CDC_PLAINTEXT_REQUIRES_ISOLATED_TEST$"
            ):
                cdc.settings(self.settings_path)

    def test_explicit_replay_uses_selected_source_and_private_request(self):
        """承認した再処理だけが選択表を別領域に再構成する。"""
        source = SimpleNamespace(source_id="selected")
        control = object()
        catalog = object()
        request_path = self.root / "replay.json"
        request_path.touch(mode=0o600)
        request_path.write_text(json.dumps({"source_id": "selected"}))
        replay = Mock(
            return_value=SimpleNamespace(bronze_count=3, quarantine_count=0)
        )
        modules = {
            "infra.cdc.generic_replay": SimpleNamespace(
                ReplayRequest=SimpleNamespace,
                replay_history=replay,
            ),
        }
        with (
            patch.dict(sys.modules, modules),
            patch.object(cdc, "REPLAY", request_path),
            patch.object(cdc, "open_catalog", return_value=catalog),
            patch("builtins.print") as log,
        ):
            cdc.run_replay((source,), control, "live")
            self.assertEqual(replay.call_args.kwargs["live_namespace"], "live")
            self.assertIs(replay.call_args.kwargs["source"], source)
            self.assertIs(replay.call_args.kwargs["control"], control)
            self.assertIs(replay.call_args.kwargs["catalog"], catalog)
            self.assertEqual(
                json.loads(log.call_args.args[0]),
                {
                    "event": "cdc.replay_complete",
                    "bronze_count": 3,
                    "quarantine_count": 0,
                },
            )
            replay.reset_mock()
            with self.assertRaisesRegex(
                ValueError, "^CDC_REPLAY_SOURCE_NOT_SELECTED$"
            ):
                cdc.run_replay((), control, "live")
            replay.assert_not_called()
            request_path.chmod(0o640)
            with self.assertRaisesRegex(
                ValueError, "^CDC_REPLAY_UNTRUSTED_FILE$"
            ):
                cdc.run_replay((source,), control, "live")
            replay.assert_not_called()

    def test_diagnostic_sink_logs_only_approved_event_fields(self):
        """外部メッセージ、未知コード、例外詳細を表示しない。"""
        sink = cdc.DiagnosticHandler()
        outputs = (
            ("CDC_BATCH_COMMITTED events=%s partition=%s", (2, 0)),
            (
                "CDC_BATCH_STOP code=%s stage=%s",
                ("SCHEMA_CHANGE_REQUIRES_APPROVAL", "checkpointed"),
            ),
            (
                "CDC_BATCH_STOP code=%s stage=%s",
                ("SECRET_CUSTOMER_RECORD", "polled"),
            ),
            ("password=%s", ("sensitive-example",)),
            ("CDC_BATCH_COMMITTED events=%s partition=%s", ("private", 0)),
        )
        with patch("builtins.print") as printed:
            for message, fields in outputs:
                sink.emit(
                    logging.LogRecord(
                        cdc.RUNTIME_LOGGER,
                        logging.INFO,
                        "/private/path",
                        0,
                        message,
                        fields,
                        None,
                    )
                )
            sink.emit(
                logging.LogRecord(
                    "broker.thirdparty",
                    logging.INFO,
                    "untrusted",
                    0,
                    "CDC_STOPPED",
                    (),
                    None,
                )
            )
        self.assertEqual(
            [json.loads(call.args[0]) for call in printed.call_args_list],
            [
                {
                    "event": "cdc.batch_committed",
                    "events": 2,
                    "partition": 0,
                },
                {
                    "event": "cdc.batch_stopped",
                    "code": "SCHEMA_CHANGE_REQUIRES_APPROVAL",
                    "stage": "checkpointed",
                },
                {
                    "event": "cdc.batch_stopped",
                    "code": "CDC_DEPENDENCY_UNAVAILABLE",
                    "stage": "polled",
                },
            ],
        )

    def test_top_level_only_trusts_approved_boundary_types_and_codes(self):
        """既知コードでも外部SDKの例外は本文として処理しない。"""

        class BoundaryError(RuntimeError):
            """CDC本体だけが使用する型の代用。"""

        class ControlError(RuntimeError):
            """CDC制御だけが使用する型の代用。"""

            code = "CONTROL_NAME_INVALID"

        fake_modules = {
            "infra.cdc.generic_contract": SimpleNamespace(
                BoundaryError=BoundaryError,
            ),
            "infra.cdc_control.model": SimpleNamespace(
                ControlError=ControlError,
            ),
        }
        with patch.dict(sys.modules, fake_modules):
            cases = (
                (
                    BoundaryError("CAPTURE_GENERATION_CHANGED"),
                    "CAPTURE_GENERATION_CHANGED",
                ),
                (
                    ValueError("CDC_SETTINGS_UNTRUSTED_FILE"),
                    "CDC_SETTINGS_UNTRUSTED_FILE",
                ),
                (ControlError("private-value"), "CONTROL_NAME_INVALID"),
                (
                    OSError("CAPTURE_GENERATION_CHANGED"),
                    "CDC_DEPENDENCY_UNAVAILABLE",
                ),
                (BoundaryError("SECRET_TOKEN"), "CDC_DEPENDENCY_UNAVAILABLE"),
                (
                    ValueError("user@example.invalid"),
                    "CDC_DEPENDENCY_UNAVAILABLE",
                ),
            )
            for error, expected in cases:
                self.assertEqual(cdc.stop_code(error), expected)

    def test_replay_cli_reports_unverified_terminal_audit_safely(self):
        """端末監査が未確定なら、非公開の原因を出さずCLIは失敗する。"""
        from infra.cdc.generic_contract import BoundaryError

        error = BoundaryError("CDC_REPLAY_TERMINAL_UNVERIFIED")
        error.__cause__ = OSError("synthetic-private-backend-detail")
        with (
            patch.object(cdc, "main", side_effect=error) as run,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as result,
        ):
            cdc.cli(["replay"])
        run.assert_called_once_with("replay")
        self.assertEqual(result.exception.code, 1)
        self.assertEqual(
            stdout.getvalue().splitlines(),
            [
                json.dumps(
                    {
                        "event": "cdc.runtime_stopped",
                        "code": "CDC_REPLAY_TERMINAL_UNVERIFIED",
                    }
                )
            ],
        )
        self.assertEqual(stderr.getvalue(), "")
