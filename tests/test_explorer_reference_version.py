"""Explorerの採用版をComposeと公開リファレンスの間で照合する。"""

import re
import unittest

from tests.test_standard_poc_compose import ROOT, services


class ExplorerReferenceVersionTest(unittest.TestCase):
    """二つの版表記がdigest固定イメージと一致することを確認する。"""

    def test_reference_versions_match_pinned_compose_tag(self):
        """採用版表と配布条件表の片方だけが古い場合も検出する。"""
        image = services("deploy/operations/compose.tools.yaml")[
            "influx-explorer"
        ]["image"]
        match = re.fullmatch(
            r"docker\.io/influxdata/influxdb3-ui:(\d+\.\d+\.\d+)"
            r"@sha256:[0-9a-f]{64}",
            image,
        )
        self.assertIsNotNone(match, "Explorer image requires a pinned tag")
        version = match.group(1)
        document = (ROOT / "docs/reference/REFERENCES.md").read_text(
            encoding="utf-8"
        )
        patterns = (
            r"^\| InfluxDB 3 Core、Explorer \| 3 Coreはdigest固定、Explorer "
            r"(\d+\.\d+\.\d+) \|",
            r"^\| InfluxDB 3 Explorer (\d+\.\d+\.\d+) \|",
        )
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                self.assertEqual(
                    re.findall(pattern, document, re.MULTILINE), [version]
                )
