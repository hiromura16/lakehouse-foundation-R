"""Explorerだけのプロキシ除外とCIの検証条件を固定する。"""

import re
import unittest
from unittest.mock import Mock, patch

from tests.integration.native.explorer_acceptance import (
    BYPASS,
    CORE,
    LOWER,
    SERVER,
    UPPER,
    check_model,
    retained,
)
from tests.integration.native.standard_poc import fixture, require_ready
from tests.test_standard_poc_compose import ROOT, services


class ExplorerProxyTest(unittest.TestCase):
    """既定の両変数・名前の順番とCIの独立した入力を確認する。"""

    def test_only_explorer_adds_targets_to_case_specific_value(self):
        tools = services("deploy/operations/compose.tools.yaml")
        environment = tools["influx-explorer"]["environment"]
        for key in ("NO_PROXY", "no_proxy"):
            self.assertEqual(
                environment[key],
                f"${{{key}:-localhost,127.0.0.1,::1}},{BYPASS}",
            )
        for name, service in tools.items():
            if name != "influx-explorer":
                self.assertFalse(
                    any(
                        BYPASS in str(env_value)
                        for env_value in service.get(
                            "environment", {}
                        ).values()
                    )
                )

    def test_proxy_fixture_does_not_supply_or_override_no_proxy(self):
        self.assertNotIn("influx-explorer", fixture("gui")["services"])
        for stage in ("tools", "alerting"):
            overlay = fixture(stage)
            service = overlay["services"]["influx-explorer"]
            self.assertEqual(
                set(service["environment"]),
                {"http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"},
            )
            self.assertTrue(overlay["networks"]["proxy_probe"]["internal"])
            self.assertNotIn("ports", overlay["services"]["probe-proxy"])

    def test_hosted_override_keeps_native_loopback_probe_without_targets(self):
        """合成proxy上書きでも内蔵probeのループバックだけ直接接続する。"""
        workflow = (ROOT / ".github/workflows/native.yml").read_text(
            encoding="utf-8"
        )
        self.assertNotEqual(UPPER, LOWER)
        for name, value in (("NO_PROXY", UPPER), ("no_proxy", LOWER)):
            with self.subTest(name=name):
                self.assertEqual(
                    re.findall(rf"^ +export {name}=(.+)$", workflow, re.M),
                    [value],
                )
                entries = set(value.split(","))
                self.assertLessEqual(
                    {"localhost", "127.0.0.1", "::1"}, entries
                )
                self.assertFalse(entries & {*BYPASS.split(","), "*"})

    def test_resolved_case_sensitive_values_are_checked_independently(self):
        environment = {
            "NO_PROXY": f"{UPPER},{BYPASS}",
            "no_proxy": f"{LOWER},{BYPASS}",
        }
        model = {"services": {"influx-explorer": {"environment": environment}}}
        check_model(model, UPPER, LOWER)
        environment["no_proxy"] = environment["NO_PROXY"]
        with self.assertRaisesRegex(ValueError, "LOWER_MISMATCH"):
            check_model(model, UPPER, LOWER)

    def test_retained_accepts_only_the_same_core_origin_and_active_id(self):
        explorer = Mock()
        identifier = "12"
        for url in (CORE, f"{CORE}/"):
            with self.subTest(url=url):
                explorer.json.side_effect = [
                    [{"id": 12, "name": SERVER, "influxServer": url}],
                    {"id": 12},
                ]
                retained(explorer, identifier)
        for record, active, reason in (
            ({"id": 99}, {"id": 12}, "REGISTERED_ID_MISMATCH"),
            (
                {"influxServer": f"{CORE}/other"},
                {"id": 12},
                "REGISTERED_ORIGIN_MISMATCH",
            ),
            ({}, {"id": 99}, "ACTIVE_ID_MISMATCH"),
            ({}, None, "ACTIVE_ID_MISSING"),
        ):
            with self.subTest(reason=reason):
                registered = {"id": 12, "name": SERVER, "influxServer": CORE}
                registered.update(record)
                explorer.json.side_effect = [[registered], active]
                with self.assertRaisesRegex(ValueError, reason):
                    retained(explorer, identifier)

    @patch("tests.integration.native.standard_poc.time.sleep")
    @patch("tests.integration.native.standard_poc.state")
    def test_explorer_rechecks_only_same_starting_container(
        self, state, sleep
    ):
        """固定コンテナの開始中だけ待ち、正常になってから進む。"""
        state.side_effect = ["running starting", "running healthy"]
        require_ready("influx-explorer", "fixture")
        self.assertEqual(state.call_count, 2)
        self.assertTrue(
            all(call.args[0] == "fixture" for call in state.call_args_list)
        )
        sleep.assert_called_once_with(1)

    @patch("tests.integration.native.standard_poc.time.sleep")
    @patch("tests.integration.native.standard_poc.state")
    def test_docker_health_still_fails_closed(self, state, sleep):
        """異常・終了・未準備に加え、開始中の持続も成功にしない。"""
        cases = (
            ("influx-explorer", ["running unhealthy"], 0),
            ("influx-explorer", ["running starting", "exited unhealthy"], 1),
            ("influx-explorer", ["running starting", "running none"], 1),
            ("influx-explorer", ["running starting"] * 31, 30),
            ("prometheus", ["running starting"], 0),
            ("prometheus", ["running none"], 0),
        )
        for role, statuses, waited in cases:
            with self.subTest(role=role, statuses=statuses[:2]):
                state.side_effect = statuses
                sleep.reset_mock()
                with self.assertRaisesRegex(ValueError, "SERVICE_NOT_READY"):
                    require_ready(role, "fixture")
                self.assertEqual(sleep.call_count, waited)
        state.side_effect = ["running none", "running healthy"]
        require_ready("influx-explorer", "fixture")
        require_ready("prometheus", "fixture")
