"""動的CDCの読み取りが既存リソースを変更しないことを検証する。"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cdc_infrastructure as cdc  # noqa: E402
from cdc_table_config import parse_table_config  # noqa: E402


class ObserveSelectionTest(unittest.TestCase):
    """実環境を使わず、存在・未登録・異常の区別を試験する。"""

    def setUp(self):
        self.selected = parse_table_config(
            b'{"version":2,"database":"fixture","tables":['
            b'{"schema":"sample","table":"events","enabled":true,'
            b'"primary_key":["id"],"current_state":true,'
            b'"capture_generation":"capture-'
            + b"a" * 64
            + b'"}]}'
        )
        self.layout = cdc.configured_topic_layout(self.selected)
        self.values = {
            "SQL_DATABASE": "fixture",
            "SQL_HOST": "sql.example.test",
            "SQL_PORT": "1433",
            "SQL_CERT_HOST": "sql.example.test",
        }

    def test_dynamic_contract_changes_only_capture_selection(self):
        another = parse_table_config(
            b'{"version":2,"database":"fixture","tables":['
            b'{"schema":"other","table":"logs","enabled":true,'
            b'"primary_key":[],"current_state":false,'
            b'"capture_generation":"capture-'
            + b"a" * 64
            + b'"}]}'
        )
        alternate = cdc.connector_contract(self.values, another)
        current = cdc.connector_contract(self.values, self.selected)
        self.assertEqual(current["table.include.list"], r"sample\.events")
        self.assertNotIn("column.include.list", current)
        alias = current["transforms"]
        self.assertEqual(
            current[f"transforms.{alias}.header"],
            "x-foundation-cdc-generation",
        )
        self.assertEqual(
            current[f"transforms.{alias}.value.literal"], "capture-" + "a" * 64
        )

        def physical_keys(data):
            return {
                key: val
                for key, val in data.items()
                if key
                not in {"table.include.list", "transforms", "predicates"}
                and not key.startswith(("transforms.", "predicates."))
            }

        self.assertEqual(
            physical_keys(alternate),
            physical_keys(current),
        )

    def test_unregistered_and_data_not_created_are_distinct(self):
        runtime = SimpleNamespace(
            values=self.values,
            container=Mock(return_value="connector-proof"),
            check_private_sql=Mock(),
            broker=Mock(
                return_value=(
                    0,
                    "\n".join((*self.layout.infrastructure, "unrelated-data")),
                    "",
                )
            ),
            http=Mock(),
        )
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic") as check_topic,
            patch.object(cdc, "require_own_connector", return_value=False),
        ):
            report = cdc.observe_selected_cdc(runtime, self.selected)
        self.assertEqual(report["connector_state"], "not-registered")
        self.assertIsNone(report["connector_matches_selection"])
        self.assertEqual(report["existing_data_topics"], [])
        self.assertEqual(
            report["required_data_topics_missing"], list(self.layout.data)
        )
        self.assertEqual(
            report["data_topics"], {self.layout.data[0]: "not-created"}
        )
        self.assertEqual(check_topic.call_count, 4)
        runtime.http.assert_not_called()
        runtime.broker.assert_called_once_with("topics", ["--list"])

    def test_auto_mode_allows_data_topic_to_appear_on_first_event(self):
        runtime = SimpleNamespace(
            values=self.values | {cdc.AUTO_TOPIC_KEY: "true"},
            container=Mock(),
            check_private_sql=Mock(),
            broker=Mock(
                return_value=(0, "\n".join(self.layout.infrastructure), "")
            ),
        )
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic"),
            patch.object(cdc, "require_own_connector", return_value=False),
        ):
            report = cdc.observe_selected_cdc(runtime, self.selected)
        self.assertEqual(report["required_data_topics_missing"], [])
        self.assertEqual(
            report["data_topics"], {self.layout.data[0]: "not-created"}
        )

    def test_unhealthy_and_drift_do_not_print_config(self):
        runtime = SimpleNamespace(
            values=self.values,
            container=Mock(return_value="connector-proof"),
            check_private_sql=Mock(),
            broker=Mock(return_value=(0, self.layout.data[0], "")),
            http=Mock(return_value=(200, {"password": "synthetic-canary"})),
        )
        with (
            patch.object(cdc, "wait_until"),
            patch.object(cdc, "check_topic") as check_topic,
            patch.object(cdc, "require_own_connector", return_value=True),
            patch.object(
                cdc,
                "connector_ready",
                side_effect=cdc.StageError("CONNECTOR_OR_TASK_UNHEALTHY"),
            ),
        ):
            report = cdc.observe_selected_cdc(runtime, self.selected)
        self.assertEqual(report["connector_state"], "not-running")
        self.assertIs(report["connector_matches_selection"], False)
        self.assertEqual(
            report["existing_data_topics"], list(self.layout.data)
        )
        self.assertNotIn("synthetic-canary", str(report))
        self.assertEqual(
            sorted(self.layout.infrastructure),
            report["infrastructure_topics_missing"],
        )
        check_topic.assert_called_once_with(
            runtime,
            self.layout.data[0],
            cdc.data_topic_policy(cdc.LEGACY_NAMESPACE),
        )
        runtime.http.assert_called_once_with(
            "/connectors/" + cdc.CONNECTOR + "/config"
        )
