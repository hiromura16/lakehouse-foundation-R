"""Explorerだけのプロキシ除外とCIの検証条件を固定する。"""

import unittest
from unittest.mock import Mock

from tests.integration.native.explorer_acceptance import (
    BYPASS,
    CORE,
    LOWER,
    SERVER,
    UPPER,
    check_model,
    retained,
)
from tests.integration.native.standard_poc import fixture
from tests.test_standard_poc_compose import services


class ExplorerProxyTest(unittest.TestCase):
    """既定の両変数・名前の順番とCIの独立した入力を確認する。"""

    def test_only_explorer_adds_targets_to_case_specific_value(self):
        tools = services("compose.tools.yaml")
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
