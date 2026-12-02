"""Kafbat UIの限定例外がスキャン範囲を広げないことを検査する。"""

import copy
import json
import unittest
from datetime import UTC, datetime

from scripts import cdc_ui, cdc_ui_scan


class CdcUiScanTest(unittest.TestCase):
    """無関係な検出や未評価を成功として扱わない。"""

    def setUp(self):
        """実イメージの報告と同じ形の、無害な合成証跡を作る。"""
        self.record = json.loads(cdc_ui.IMAGE_LOCK.read_text())
        self.now = datetime(2026, 12, 3, 0, tzinfo=UTC)
        reference = (
            "ghcr.io/kafbat/kafka-ui@" + cdc_ui_scan.IMAGE.split("@")[1]
        )
        p = cdc_ui_scan.PACKAGE
        v = cdc_ui_scan.VERSION
        self.report = {
            "SchemaVersion": 2,
            "Trivy": {"Version": "0.76.2"},
            "ArtifactType": "container_image",
            "ArtifactName": reference,
            "CreatedAt": "2026-12-02T23:50:00Z",
            "Metadata": {
                "RepoDigests": [reference],
                "ImageID": cdc_ui_scan.CONFIG,
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
                "OS": {"Family": "alpine", "Name": "3.23.8"},
            },
            "Results": [
                {
                    "Class": "os-pkgs",
                    "Type": "alpine",
                    "Packages": [{"Name": "base-fixture", "Version": "1"}],
                },
                {
                    "Class": "lang-pkgs",
                    "Type": "jar",
                    "Packages": [{"Name": p, "Version": v}],
                    "Vulnerabilities": [
                        {
                            "Severity": "CRITICAL",
                            "VulnerabilityID": cve,
                            "PkgName": p,
                            "InstalledVersion": v,
                            "FixedVersion": "7.0.9",
                        }
                        for cve in sorted(cdc_ui_scan.IDS)
                    ],
                },
            ],
        }

    def test_exact_two_only(self):
        """指定されたdigestと同一の2件だけを個別に許容する。"""
        cdc_ui_scan.validate_scan(self.record, self.report, now=self.now)

    def test_additional_or_unknown_fails(self):
        """限定外の重大検出や重大度不明をブロックする。"""
        for severity in ("CRITICAL", "UNKNOWN", None):
            with self.subTest(severity=severity):
                report = copy.deepcopy(self.report)
                report["Results"][0]["Vulnerabilities"] = [
                    {"VulnerabilityID": "unrelated", "Severity": severity}
                ]
                with self.assertRaises(cdc_ui_scan.ScanRejected):
                    cdc_ui_scan.validate_scan(
                        self.record, report, now=self.now
                    )

    def test_digest_arch_release_and_stale_fail(self):
        """別digest、別アーキテクチャ、古い証跡に例外を流用しない。"""
        for key, value in [
            ("ImageID", "sha256:" + "0" * 64),
            ("ImageConfig", {"os": "linux", "architecture": "arm64"}),
        ]:
            with self.subTest(key=key):
                report = copy.deepcopy(self.report)
                report["Metadata"][key] = value
                with self.assertRaises(cdc_ui_scan.ScanRejected):
                    cdc_ui_scan.validate_scan(
                        self.record, report, now=self.now
                    )
        self.report["CreatedAt"] = "2026-12-01T23:50:00Z"
        with self.assertRaises(cdc_ui_scan.ScanRejected):
            cdc_ui_scan.validate_scan(self.record, self.report, now=self.now)

    def test_missing_coverage_or_wrong_package_fails(self):
        """OS/JAR検査結果や対象ライブラリの欠落をブロックする。"""
        report = copy.deepcopy(self.report)
        report["Results"].pop(0)
        with self.assertRaises(cdc_ui_scan.ScanRejected):
            cdc_ui_scan.validate_scan(self.record, report, now=self.now)
        report = copy.deepcopy(self.report)
        report["Results"][0]["Packages"] = [{}]
        with self.assertRaises(cdc_ui_scan.ScanRejected):
            cdc_ui_scan.validate_scan(self.record, report, now=self.now)
        findings = self.report["Results"][1]["Vulnerabilities"]
        findings[0]["PkgName"] = "another-pkg"
        with self.assertRaises(cdc_ui_scan.ScanRejected):
            cdc_ui_scan.validate_scan(self.record, self.report, now=self.now)


class IngressScanTest(unittest.TestCase):
    """入口にはKafbatの限定例外を適用しない。"""

    def setUp(self):
        """正常な入口OSの合成証跡を用意する。"""
        self.now = datetime(2026, 12, 3, 0, tzinfo=UTC)
        self.report = {
            "SchemaVersion": 2,
            "Trivy": {"Version": "0.76.2"},
            "ArtifactType": "container_image",
            "ArtifactName": cdc_ui_scan.INGRESS_SCAN_REF,
            "CreatedAt": "2026-12-02T23:50:00Z",
            "Metadata": {
                "RepoDigests": [cdc_ui_scan.INGRESS_SCAN_REF],
                "ImageID": cdc_ui_scan.INGRESS_CONFIG,
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
                "OS": {"Family": "alpine", "Name": "3.24.4"},
            },
            "Results": [
                {
                    "Class": "os-pkgs",
                    "Type": "alpine",
                    "Packages": [{"Name": "nginx", "Version": "fixture"}],
                },
            ],
        }

    def test_strict_ingress_pass_and_no_exceptions(self):
        """別コンポーネントの重大・不明は不合格にする。"""
        cdc_ui_scan.validate_ingress_scan(self.report, now=self.now)
        for severity in ("CRITICAL", "UNKNOWN"):
            self.report["Results"][0]["Vulnerabilities"] = [
                {"VulnerabilityID": "CVE-2026-47890", "Severity": severity},
            ]
            with self.subTest(severity=severity):
                with self.assertRaises(cdc_ui_scan.ScanRejected):
                    cdc_ui_scan.validate_ingress_scan(
                        self.report, now=self.now
                    )
