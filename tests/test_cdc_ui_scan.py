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
    """入口例外は固定OSの指定UNKNOWNにしか適用しない。"""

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

    def test_no_findings_or_kafbat_exception_crossover(self):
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

    @staticmethod
    def row(cve, package, installed, fixed):
        """Alpineの生JSONと同形の合成データを返す。"""
        return {
            "Severity": "UNKNOWN",
            "VulnerabilityID": cve,
            "PkgName": package,
            "InstalledVersion": installed,
            "FixedVersion": fixed,
            "Status": "fixed",
            "DataSource": {"ID": "alpine", "Name": "Alpine Secdb"},
        }

    def test_exact_five_unknown_rows_pass(self):
        """2 CVE・5 OSパッケージだけを例外として受け入れる。"""
        result = self.report["Results"][0]
        rows = (
            ("CVE-2026-140044", "busybox", "1.37.0-r31", "1.37.0-r32"),
            ("CVE-2026-140044", "busybox-binsh", "1.37.0-r31", "1.37.0-r32"),
            ("CVE-2026-140044", "ssl_client", "1.37.0-r31", "1.37.0-r32"),
            ("CVE-2026-120666", "libcrypto3", "3.5.9-r1", "3.5.10-r0"),
            ("CVE-2026-120666", "libssl3", "3.5.9-r1", "3.5.10-r0"),
        )
        result["Packages"].extend(
            {"Name": pkg, "Version": installed}
            for _, pkg, installed, _ in rows
        )
        result["Vulnerabilities"] = [self.row(*row) for row in rows]
        cdc_ui_scan.validate_ingress_scan(self.report, now=self.now)
        result["Vulnerabilities"][0]["Severity"] = "HIGH"
        cdc_ui_scan.validate_ingress_scan(self.report, now=self.now)
        result["Vulnerabilities"].append(result["Vulnerabilities"][-1])
        with self.assertRaises(cdc_ui_scan.ScanRejected):
            cdc_ui_scan.validate_ingress_scan(self.report, now=self.now)

    def with_busybox(self):
        """照合可能な1件の報告を返す。"""
        report = copy.deepcopy(self.report)
        result = report["Results"][0]
        result["Packages"].append({"Name": "busybox", "Version": "1.37.0-r31"})
        result["Vulnerabilities"] = [
            self.row("CVE-2026-140044", "busybox", "1.37.0-r31", "1.37.0-r32")
        ]
        return report

    def test_exception_row_must_match_all_fields(self):
        """CVE、パッケージ、版、出典、状態、重大度のいずれも拡張しない。"""
        changes = (
            ("VulnerabilityID", "CVE-2026-120666"),
            ("VulnerabilityID", ""),
            ("PkgName", "outside"),
            ("InstalledVersion", "1.37.0-r30"),
            ("FixedVersion", "1.37.0-r33"),
            ("Status", "affected"),
            ("DataSource", {"ID": "alpine", "Name": "another source"}),
            ("DataSource", {"ID": "nvd", "Name": "Alpine Secdb"}),
            ("DataSource", None),
            ("Severity", "CRITICAL"),
            ("Severity", None),
        )
        for field, value in changes:
            with self.subTest(field=field, value=value):
                report = self.with_busybox()
                report["Results"][0]["Vulnerabilities"][0][field] = value
                with self.assertRaises(cdc_ui_scan.ScanRejected):
                    cdc_ui_scan.validate_ingress_scan(report, now=self.now)
        for severity in ("HIGH", "UNKNOWN"):
            report = self.with_busybox()
            row = report["Results"][0]["Vulnerabilities"][0]
            row["Severity"] = severity
            row.pop("VulnerabilityID")
            with self.assertRaises(cdc_ui_scan.ScanRejected):
                cdc_ui_scan.validate_ingress_scan(report, now=self.now)

    def test_report_identity_and_scan_scope_fail_closed(self):
        """別digest、古い証跡、OS未評価や抑制マーカーでは起動しない。"""
        changes = (
            ((), "ArtifactName", "nginx@sha256:" + "a" * 64),
            ((), "CreatedAt", "2026-12-01T23:59:59Z"),
            ((), "Results", []),
            (("Metadata",), "ImageID", "sha256:" + "e" * 64),
            (("Metadata",), "RepoDigests", ["nginx@sha256:" + "a" * 64]),
            (("Metadata", "OS"), "EOSL", True),
            (("Results", 0), "Class", "lang-pkgs"),
            (("Results", 0), "Type", "debian"),
            (("Results", 0), "Packages", []),
            (("Results", 0), "Packages", [{"Name": "nginx", "Version": "1"}]),
            (("Results", 0), "Packages", [{"Name": "nginx"}, {"Name": "?"}]),
            (("Results", 0), "Vulnerabilities", None),
            (("Results", 0), "ExperimentalModifiedFindings", [{}]),
        )
        for path, field, value in changes:
            with self.subTest(path=path, field=field):
                report = self.with_busybox()
                target = report
                for segment in path:
                    target = target[segment]
                target[field] = value
                with self.assertRaises(cdc_ui_scan.ScanRejected):
                    cdc_ui_scan.validate_ingress_scan(report, now=self.now)

    def test_ingress_exception_is_not_a_kafbat_exception(self):
        """入口固有の例外をKafbat OSに移せない。"""
        fixture = CdcUiScanTest()
        fixture.setUp()
        finding = self.with_busybox()["Results"][0]["Vulnerabilities"]
        fixture.report["Results"][0]["Vulnerabilities"] = finding
        with self.assertRaises(cdc_ui_scan.ScanRejected):
            cdc_ui_scan.validate_scan(
                fixture.record, fixture.report, now=self.now
            )
