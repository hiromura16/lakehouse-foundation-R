"""汎用CDC実行入口の配線・選択を、外部接続なしで検証する。"""

import json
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
        self.tables_path = self.root / "cdc-tables.json"
        self.settings_path.touch(mode=0o600)

    def test_entry_uses_same_v2_selection_without_substituting_source(self):
        """無効行を渡さず、Kafka名とSQL Server名は区別する。"""
        self.settings_path.write_text(json.dumps(runtime_settings()))
        self.tables_path.write_text(
            json.dumps(
                {
                    "version": 2,
                    "database": "試験 DB",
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
            patch.object(cdc.logging, "disable"),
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
