"""Exercise Kafka OCI security coverage with synthetic scan receipts."""

import runpy
import unittest
from datetime import UTC, datetime, timedelta

from tests.integration.sqlserver import cdc_infrastructure_image_gate as gate

NOW = datetime(2026, 12, 1, 5, tzinfo=UTC)
KAFKA_ID = "sha256:" + "a" * 64
SCAN = runpy.run_path(str(gate.SCANNER))["scan_report"]


def packages(kind, coverage_class):
    """Build a scan class with nonempty synthetic package inventory."""
    return {
        "Type": kind,
        "Class": coverage_class,
        "Packages": [{"Name": "fixture-package"}],
    }


class CdcImageGateTest(unittest.TestCase):
    """Retain exact Kafka identity and fail-closed Alpine/JAR scans."""

    def setUp(self):
        """Set up normal Kafka coverage."""
        self.db = {
            name: {
                "Version": version,
                "UpdatedAt": NOW.isoformat(),
                "NextUpdate": (NOW + timedelta(days=1)).isoformat(),
            }
            for name, version in (("VulnerabilityDB", 2), ("JavaDB", 1))
        }
        self.raw = {
            "Metadata": {
                "ImageID": KAFKA_ID,
                "OS": {"Family": "alpine", "Name": "3.23"},
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
            },
            "Results": [
                packages("jar", "lang-pkgs"),
                packages("alpine", "os-pkgs"),
            ],
        }

    def evaluate(self, records=None):
        """Run actual scanner aggregation and the Kafka policy."""
        if records is None:
            records = [{"image_id": KAFKA_ID, **SCAN(self.raw, KAFKA_ID)}]
        return gate.evaluate(KAFKA_ID, self.db, records, self.raw, SCAN, NOW)

    def test_report_high_with_and_without_fix(self):
        """Retain HIGH counts, no matter whether a fix is listed."""
        for value in ("update-version", None):
            self.raw["Results"][0].setdefault("Vulnerabilities", []).append(
                {"Severity": "HIGH", "FixedVersion": value}
            )
        result = self.evaluate()
        self.assertEqual(result["os_coverage"], "trivy_evaluated")
        self.assertEqual(
            result["counts"]["jar"]["HIGH"],
            {"fix_available": 1, "no_fix_listed": 1},
        )

    def test_alpine_os_coverage_required(self):
        """A language-only result cannot waive Kafka OS coverage."""
        self.raw["Results"].pop()
        with self.assertRaisesRegex(ValueError, "KAFKA_OS_COVERAGE_MISSING"):
            self.evaluate()

    def test_missing_jar_and_unexpected_scope(self):
        """Missing or extra report rows cannot become a clean scan."""
        for rows, reason in (
            ([packages("alpine", "os-pkgs")], "JAR_INVENTORY"),
            ([packages("node-pkg", "lang-pkgs")], "UNEXPECTED_RESULT"),
            ([{"Type": "jar", "Class": "lang-pkgs"}], "INVENTORY"),
        ):
            with self.subTest(rows=rows):
                self.raw["Results"] = rows
                with self.assertRaisesRegex(ValueError, reason):
                    self.evaluate()

    def test_critical_with_and_without_fix(self):
        """Any critical blocks, not just those with published patches."""
        for row in self.raw["Results"]:
            for version in (None, "repair-version"):
                row["Vulnerabilities"] = [
                    {"Severity": "CRITICAL", "FixedVersion": version}
                ]
                with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                    self.evaluate()
            del row["Vulnerabilities"]

    def test_bad_scan_binding_receipt_and_arch(self):
        """Reports from other images or architectures are rejected."""
        different = "sha256:" + "c" * 64
        with self.assertRaisesRegex(ValueError, "TRIVY_RECORD_ID"):
            self.evaluate([{"image_id": different}])
        self.raw["Metadata"]["ImageID"] = different
        with self.assertRaisesRegex(ValueError, "IMAGE_ID_CHANGED"):
            self.evaluate()
        self.raw["Metadata"]["ImageID"] = KAFKA_ID
        self.raw["Metadata"]["ImageConfig"]["architecture"] = "arm64"
        with self.assertRaisesRegex(ValueError, "TRIVY_PLATFORM"):
            self.evaluate()

    def test_reject_missing_or_extra_records(self):
        """The inspected Kafka receipt corresponds to exactly one scan."""
        for records in ([], [{"image_id": KAFKA_ID}] * 2):
            with self.assertRaisesRegex(ValueError, "SCAN_INVENTORY_MISMATCH"):
                self.evaluate(records)

    def test_metadata_required_current_and_bounded(self):
        """Old, missing, expired or untyped DB evidence cannot pass."""
        java = self.db["JavaDB"]
        for field, value in (
            ("UpdatedAt", "1999-01-01T00:00:00+00:00"),
            ("NextUpdate", NOW.isoformat()),
            ("Version", True),
        ):
            with self.subTest(field=field):
                old = java[field]
                java[field] = value
                with self.assertRaises(ValueError):
                    self.evaluate()
                java[field] = old
        del self.db["JavaDB"]
        with self.assertRaises(KeyError):
            self.evaluate()
