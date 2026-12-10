"""Connector更新を旧履歴の確認と純追加のみに制限する。"""

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cdc_infrastructure as cdc  # noqa: E402
from cdc_table_config import parse_table_config  # noqa: E402


class SelectionUpdateTest(unittest.TestCase):
    """業務DBに接続せず、更新の境界条件を確認する。"""

    def setUp(self):
        self.selected = parse_table_config(
            b'{"schema_version":1,"source":{"database":"fixture"},"tables":['
            b'{"schema":"sample","table":"a","enabled":true,'
            b'"primary_key":["id"],"current_state":true,'
            b'"capture_generation":"capture-'
            + b"a" * 64
            + b'"},'
            + b'{"schema":"sample","table":"b","enabled":true,'
            b'"primary_key":["id"],"current_state":true,'
            b'"capture_generation":"capture-' + b"a" * 64 + b'"}]}'
        )
        self.runtime = SimpleNamespace(
            values={
                "SQL_DATABASE": "fixture",
                "SQL_HOST": "sql.example.test",
                "SQL_PORT": "1433",
                "SQL_CERT_HOST": "sql.example.test",
            },
            http=Mock(),
            container=Mock(),
            check_private_sql=Mock(),
        )
        self.config = cdc.connector_contract(
            self.runtime.values, self.selected, discover_schema=True
        )
        prior = replace(self.selected, tables=self.selected.tables[:1])
        self.preexisting = cdc.connector_contract(
            self.runtime.values, prior, discover_schema=True
        )

    def history(self, *changes):
        """Debeziumの固定版で用いるJSONフレームを合成する。"""
        frames = []
        for i, change in enumerate(changes):
            record = {
                "source": {},
                "position": {},
                "databaseName": "fixture",
                "tableChanges": [change],
            }
            frames.append(
                cdc.FIELD.join(
                    ("Partition:0", f"Offset:{i}", "null", json.dumps(record))
                )
            )
        return (cdc.RECORD.join(frames) + cdc.RECORD).encode()

    def test_history_must_contain_both_live_table_ids(self):
        a = {"id": '"fixture"."sample"."a"', "type": "CREATE"}
        b = {"id": '"fixture"."sample"."b"', "type": "CREATE"}
        self.assertTrue(
            cdc.history_contains_tables(self.history(a, b), 2, self.selected)
        )
        self.assertFalse(
            cdc.history_contains_tables(self.history(a), 1, self.selected)
        )
        drop = {**b, "type": "DROP"}
        self.assertFalse(
            cdc.history_contains_tables(
                self.history(a, b, drop), 3, self.selected
            )
        )

    def test_changed_identity_prevents_any_put(self):
        actual = {**self.preexisting, "topic.prefix": "foreign"}
        self.runtime.http.return_value = (200, actual)
        with (
            patch.object(cdc, "ensure_selected_topics"),
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "require_own_connector", return_value=True),
            self.assertRaisesRegex(cdc.StageError, "^CONNECTOR_CONFIG_DRIFT$"),
        ):
            cdc.update_selected_connector(self.runtime, self.selected)
        self.assertEqual(self.runtime.http.call_count, 1)
        self.assertFalse(self.runtime.http.call_args.kwargs)

    def test_changed_capture_marker_on_old_table_prevents_any_put(self):
        """既存表の捕捉履歴を新しいマーカーで上書きしない。"""
        actual = {
            key: "capture-" + "f" * 64
            if key.endswith(".value.literal")
            else value
            for key, value in self.preexisting.items()
        }
        self.runtime.http.return_value = (200, actual)
        with (
            patch.object(cdc, "ensure_selected_topics") as provision,
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "require_own_connector", return_value=True),
            self.assertRaisesRegex(cdc.StageError, "^CONNECTOR_CONFIG_DRIFT$"),
        ):
            cdc.update_selected_connector(self.runtime, self.selected)
        provision.assert_called_once_with(
            self.runtime, self.selected, initialize=False
        )
        self.runtime.http.assert_called_once()
        self.assertFalse(self.runtime.http.call_args.kwargs)

    def test_exact_addition_put_once_then_verifies_identity_and_position(self):
        self.runtime.http.side_effect = (
            (200, self.preexisting),
            (200, self.preexisting),
            (200, None),
        )
        with (
            patch.object(
                cdc, "ensure_selected_topics", return_value=("a", "b")
            ),
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "require_own_connector", return_value=True),
            patch.object(cdc, "selected_topic_ids", return_value={"a": "id"}),
            patch.object(cdc, "selected_commit_lsn", return_value="0001"),
            patch.object(cdc, "require_selected_history", return_value=2),
            patch.object(cdc, "registered_config", return_value=True),
        ):
            observed = cdc.update_selected_connector(
                self.runtime, self.selected
            )
        self.assertEqual(observed, ("a", "b"))
        self.assertEqual(self.runtime.http.call_count, 3)
        self.runtime.http.assert_called_with(
            "/connectors/" + cdc.CONNECTOR + "/config", put=self.config
        )

    def test_schema_discovery_needs_hosted_and_image_proof(self):
        """合成テーブルでも証跡なしに履歴取得範囲を広げない。"""
        import contextlib
        import io
        import os

        table_path = (
            Path.cwd()
            / "infra/cdc-infrastructure/config/examples"
            / "generic-cdc-tables-minimal.json"
        )
        values = {
            **self.runtime.values,
            "SQL_DATABASE": "dwh_poc",
            "SQL_HOST": "cdc-infrastructure-sql",
            "KAFKA_IMAGE": "example.invalid/kafka@sha256:" + "a" * 64,
            "CONNECT_IMAGE": "example.invalid/connect@sha256:" + "b" * 64,
        }
        args = (
            "cdc_infrastructure.py",
            "--env-file",
            "/fixture/guarded.env",
            "--table-config",
            str(table_path),
            "--discover-isolated-db-schema",
            "plan",
        )
        for hosted, proofs, want, diagnostic in (
            (False, {}, 1, "CDC_SCHEMA_DISCOVERY_HOSTED_FIXTURE_ONLY"),
            (True, {}, 1, "CDC_SCHEMA_DISCOVERY_IMAGE_PROOF_REQUIRED"),
            (True, {"KAFKA_IMAGE": {}, "CONNECT_IMAGE": {}}, 0, ""),
        ):
            with (
                self.subTest(hosted=hosted, want=want, diagnostic=diagnostic),
                patch.dict(os.environ, {}, clear=True),
                patch.object(sys, "argv", args),
                patch.object(cdc, "hosted_fixture", return_value=hosted),
                patch.object(cdc, "read_settings", return_value=values),
                patch.object(
                    cdc, "Runtime", return_value=SimpleNamespace(images=proofs)
                ),
                contextlib.redirect_stdout(io.StringIO()) as output,
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                self.assertEqual(cdc.main(), want)
                self.assertEqual(stderr.getvalue().strip(), diagnostic)
                if want == 0:
                    self.assertIs(
                        json.loads(output.getvalue())[
                            "isolated_database_schema_discovery"
                        ],
                        True,
                    )
