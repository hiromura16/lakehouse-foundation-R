"""監視受入試験自体が偽陽性にならないことを合成応答で固定する。"""

import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

MODULE = Path(__file__).parent / "integration/observability/acceptance.py"
FUNCTIONS = runpy.run_path(str(MODULE))


class ObservabilitySamplesTest(unittest.TestCase):
    """HTTPの実機接続やDockerを使わず、受入判定だけを検査する。"""

    def test_text_needs_finite_value(self):
        """宣言だけ、オーバーフロー、NaN、±Infは試料に含めない。"""
        names = ("declaration", "overflow", "nan", "pos", "neg", "finite")
        content = """
# TYPE declaration gauge
overflow{test="fixed"} 1e999
nan NaN
pos +Inf
neg -Inf
finite{test="fixed"} -2.3e-4 1234
"""
        self.assertEqual(FUNCTIONS["metrics_body"](content, names), {"finite"})

    def test_prometheus_matches_instance_and_finite_value(self):
        """別取得先や非有限の同名指標を本来の実試料と取り違えない。"""
        expected = {
            "job": "infra-container-fixture",
            "instance": "infra-cadvisor:8080",
            "id": "/",
        }
        unrelated = {**expected, "instance": "other:8080"}
        wrong_group = {**expected, "id": "/other"}
        rows = [
            {"metric": unrelated, "value": [123, "1"]},
            {"metric": wrong_group, "value": [123, "1"]},
            *[
                {"metric": expected, "value": [123, value]}
                for value in ("NaN", "+Inf", "-Inf", "1e999")
            ],
        ]
        actual = FUNCTIONS["has_sample"]
        self.assertFalse(actual(rows, expected))
        rows.append({"metric": expected, "value": [123, "0"]})
        self.assertTrue(actual(rows, expected))
        self.assertFalse(actual(rows, expected, lambda value: value > 0))
        rows.append({"metric": expected, "value": [123, "1"]})
        self.assertTrue(actual(rows, expected, lambda value: value == 1))

    def test_up_expression_and_wrong_instance(self):
        """UP照会自体もジョブと期待インスタンスに絞り、偽応答を拒否。"""
        actual = FUNCTIONS["assert_exporter_samples"]
        scope = actual.__globals__
        endpoint = FUNCTIONS["ENDPOINTS"]["infra-node"]
        rows = [
            {
                "metric": {"job": "infra-vm", "instance": "other:9100"},
                "value": [123, "1"],
            }
        ]

        def one_probe(probe, label):
            """タイムアウトを待たずに、最初の応答の判定で終了する。"""
            self.assertFalse(probe())
            raise RuntimeError(label)

        def query_for_probe(_compose, expression):
            """実際に発行するUP式にも期待インスタンスが必要。"""
            self.assertEqual(
                expression,
                'up{job="infra-vm",instance="infra-node:9100"} == 1',
            )
            return rows

        with (
            patch.dict(scope, {"assert_exporter_identity": lambda *_: None}),
            patch.dict(scope, {"wait_for": one_probe}),
            patch.dict(scope, {"query": query_for_probe}),
            patch.dict(
                scope, {"run": lambda *_: self.fail("unexpected scrape")}
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "OBS_SCRAPE_DOWN"):
                actual(("fixture",), "infra-node", endpoint)

    def test_http_status_rejects_redirect(self):
        """2xx推測をせず、直接のHTTP 200だけを合格とする。"""
        validate = FUNCTIONS["validate_metrics_response"]
        validate("  HTTP/1.1 200 OK\n")
        for headers in (
            "HTTP/1.1 301 Moved\n  HTTP/1.1 200 OK\n",
            "HTTP/1.1 403 Forbidden\n",
            "",
        ):
            with self.subTest(headers=headers):
                with self.assertRaisesRegex(RuntimeError, "OBS_METRICS_HTTP"):
                    validate(headers)
