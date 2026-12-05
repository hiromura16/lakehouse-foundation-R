"""本運用とPoCのイメージ・公開範囲、wgetの通信先を固定する。"""

import re
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
PROBES = {
    "compose.yaml": {
        "blackbox": "http://127.0.0.1:9115/-/healthy",
        "prometheus": "http://127.0.0.1:9090/-/ready",
        "grafana": "http://127.0.0.1:3000/api/health",
        "read-api": "http://127.0.0.1:8080/_gateway-health",
        "health-relay": "http://127.0.0.1:8120/_relay-health",
    },
    "deploy/operations/compose.gui.yaml": {
        "ops-proxy": "http://127.0.0.1:8501/_proxy-health",
    },
    "deploy/operations/compose.tools.yaml": {
        "tools-portal": "http://127.0.0.1:8060/_health",
    },
    "deploy/monitoring/compose.alerting.yaml": {
        "alertmanager": "http://127.0.0.1:9093/-/ready",
    },
}
PUBLISH = {
    "compose.yaml": {
        "lakehouse": [(18502, 8080)],
        "grafana": [(18501, 3000)],
    },
    "deploy/operations/compose.gui.yaml": {"ops-proxy": [(18503, 8501)]},
    "poc/compose.diagnostics.yaml": {
        "ops-proxy": [(18504, 8181), (18505, 9090)]
    },
    "deploy/operations/compose.tools.yaml": {
        "openobserve": [(18508, 5080)],
        "influxdb3": [(18510, 8181)],
        "tools-portal": [(18506, 8060), (18509, 8062)],
    },
    "deploy/monitoring/compose.alerting.yaml": {},
}
BIND = re.compile(
    r"(127\.0\.0\.1|\$\{LAKEHOUSE_BIND_IP:-127\.0\.0\.1\}):"
    r"\$\{[A-Z0-9_]+:-([0-9]+)\}:([0-9]+)"
)


def services(file):
    """対象ComposeのサービスだけをYAMLとして読み込む。"""
    return yaml.safe_load((ROOT / file).read_text(encoding="utf-8"))[
        "services"
    ]


class DeploymentBoundaryTest(unittest.TestCase):
    """診断用ポートはPoCに置き、運用UI自体はループバックに限定する。"""

    def test_exact_loopback_wget_options(self):
        for file, targets in PROBES.items():
            config = services(file)
            for name, url in targets.items():
                with self.subTest(file=file, service=name):
                    self.assertEqual(
                        config[name]["healthcheck"]["test"],
                        [
                            "CMD",
                            "wget",
                            "-Y",
                            "off",
                            "-q",
                            "-O",
                            "/dev/null",
                            url,
                        ],
                    )

    def test_no_wget_proxy_bypass_on_non_loopback(self):
        for file in (*PROBES, "examples/marimo/compose.yaml"):
            for name, service in services(file).items():
                command = service.get("healthcheck", {}).get("test", [])
                if "wget" not in " ".join(command):
                    continue
                for url in re.findall(
                    r'https?://[^\s"\x27]+', " ".join(command)
                ):
                    if urlsplit(url).hostname not in {
                        "localhost",
                        "127.0.0.1",
                        "::1",
                    }:
                        with self.subTest(file=file, service=name):
                            self.assertNotRegex(
                                " ".join(command), r"\s-Y\s+off\b"
                            )
        example = services("examples/marimo/compose.yaml")["gateway"]
        self.assertNotIn("-Y", example["healthcheck"]["test"])

    def test_no_additional_or_internal_host_publications(self):
        for file, expected in PUBLISH.items():
            actual = {}
            for name, service in services(file).items():
                if not service.get("ports"):
                    continue
                actual[name] = []
                for binding in service["ports"]:
                    match = BIND.fullmatch(binding)
                    self.assertIsNotNone(match, file)
                    bind, published, target = match.groups()
                    expected_bind = (
                        "127.0.0.1"
                        if name in {"ops-proxy", "tools-portal"}
                        else "${LAKEHOUSE_BIND_IP:-127.0.0.1}"
                    )
                    self.assertEqual(bind, expected_bind, name)
                    actual[name].append((int(published), int(target)))
            self.assertEqual(actual, expected, file)

    def test_poc_selects_its_image_and_requires_a_separate_landing_setting(
        self,
    ):
        """明示したPoCの重ね合わせでのみ合成向けのイメージを選ぶ。"""
        runtime = services("compose.yaml")["lakehouse"]
        poc = services("poc/compose.yaml")["lakehouse"]
        self.assertEqual(runtime["build"]["target"], "runtime")
        self.assertEqual(poc["build"]["target"], "poc")
        self.assertNotEqual(runtime["image"], poc["image"])
        (mount,) = poc["volumes"]
        self.assertEqual(mount["target"], "/landing")
        self.assertTrue(mount["read_only"])
        self.assertFalse(mount["bind"]["create_host_path"])
        self.assertTrue(
            mount["source"].startswith("${FOUNDATION_R_POC_LANDING_DIR:?")
        )

    def test_diagnostics_use_a_dedicated_nginx_target_and_networks(self):
        """本運用の業務画面にカタログ・Prometheus直結の経路を渡さない。"""
        runtime = services("deploy/operations/compose.gui.yaml")["ops-proxy"]
        poc = services("poc/compose.diagnostics.yaml")["ops-proxy"]
        self.assertEqual(runtime["build"]["target"], "ops-proxy")
        self.assertEqual(set(runtime["networks"]), {"gui_apps"})
        self.assertEqual(poc["build"]["target"], "poc-ops-proxy")
        self.assertEqual(
            set(poc["networks"]), {"catalog_view", "metrics_view"}
        )
