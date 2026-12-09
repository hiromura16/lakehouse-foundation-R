"""Exercise the CDC-scoped policy on independently synthesized receipts."""

import runpy
import unittest
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from tests.integration.sqlserver import cdc_infrastructure_fedora as fedora
from tests.integration.sqlserver import cdc_infrastructure_image_gate as gate

NOW = datetime(2026, 12, 1, 5, tzinfo=UTC)
IDS = {
    kind: "sha256:" + letter * 64
    for kind, letter in (("kafka", "a"), ("connect", "b"))
}
SCAN = runpy.run_path(str(gate.SCANNER))["scan_report"]


def packages(kind, coverage_class):
    """Build a scan class with nonempty synthetic package inventory."""
    return {
        "Type": kind,
        "Class": coverage_class,
        "Packages": [{"Name": "fixture-package"}],
    }


class CdcImageGateTest(unittest.TestCase):
    """No concession for unrelated coverage or known critical findings."""

    def setUp(self):
        """Construct the known supported Alpine/JAR plus Fedora/JAR pair."""
        self.db = {}
        for name, version in (("VulnerabilityDB", 2), ("JavaDB", 1)):
            self.db[name] = {
                "Version": version,
                "UpdatedAt": NOW.isoformat(),
                "NextUpdate": (NOW + timedelta(days=1)).isoformat(),
            }
        self.raw = []
        for kind, os_family, release in (
            ("kafka", "alpine", "3.23"),
            ("connect", "fedora", "44"),
        ):
            rows = [packages("jar", "lang-pkgs")]
            if kind == "kafka":
                rows.append(packages("alpine", "os-pkgs"))
            self.raw.append(
                {
                    "Metadata": {
                        "ImageID": IDS[kind],
                        "OS": {"Family": os_family, "Name": release},
                        "ImageConfig": {
                            "os": "linux",
                            "architecture": "amd64",
                        },
                    },
                    "Results": rows,
                }
            )
        self.report = {
            "image_id": IDS["connect"],
            "fedora_version": 44,
            "fedora_repository": gate.FEDORA_REPOSITORY,
            "metadata_updated_utc": NOW.isoformat(),
            "repomd_sha256": "a" * 64,
            "updateinfo_sha256": "b" * 64,
            "installed_fedora_rpms": 4,
            "excluded_non_fedora_package_rows": 1,
            "counts": {
                severity: {
                    "name_arch_pairs_with_vendor_update": 0,
                    "vendor_advisories_with_update": 0,
                    "unique_cves_with_vendor_update": 0,
                }
                for severity in ("Critical", "Important")
            },
        }
        self.vendor = Mock(return_value=self.report)

    def evaluate(self, records=None):
        """Run actual scanner aggregation and the narrow CDC policy."""
        if records is None:
            records = [
                {"image_id": value, **SCAN(raw, value)}
                for value, raw in zip(IDS.values(), self.raw, strict=True)
            ]
        return gate.evaluate(
            IDS, self.db, records, self.raw, SCAN, self.vendor, NOW
        )

    def test_fedora_limited_scope_and_high_recorded(self):
        """Record HIGH while leaving non-Fedora rows outside coverage."""
        for value in ("update-version", None):
            self.raw[1]["Results"][0].setdefault("Vulnerabilities", []).append(
                {
                    "Severity": "HIGH",
                    "FixedVersion": value,
                }
            )
        rows, report = self.evaluate()
        self.assertEqual(rows["kafka"]["os_coverage"], "trivy_evaluated")
        self.assertEqual(
            rows["connect"]["os_coverage"], "trivy_not_evaluated_fedora44"
        )
        self.assertEqual(
            rows["connect"]["counts"]["jar"]["HIGH"],
            {"fix_available": 1, "no_fix_listed": 1},
        )
        self.assertEqual(report["excluded_non_fedora_package_rows"], 1)
        self.vendor.assert_called_once_with(IDS["connect"])

    def test_other_slot_os_unsupported(self):
        """The vendor coverage path cannot be used for Kafka."""
        self.raw[0]["Results"].pop()
        with self.assertRaisesRegex(ValueError, "KAFKA_OS_COVERAGE_MISSING"):
            self.evaluate()
        self.vendor.assert_not_called()

    def test_other_connect_os_or_version_unsupported(self):
        """No automatic admissions for another distro or Fedora release."""
        for os_guess in (
            {"Family": "debian", "Name": "44"},
            {"Family": "fedora", "Name": "45"},
        ):
            with self.subTest(os=os_guess):
                self.raw[1]["Metadata"]["OS"] = os_guess
                with self.assertRaisesRegex(ValueError, "UNEXPECTED_OS"):
                    self.evaluate()
        self.vendor.assert_not_called()

    def test_missing_jar_and_unexpected_scope(self):
        """Missing or extra report rows cannot become a clean scan."""
        original = self.raw[1]["Results"]
        for rows, reason in (
            ([], "JAR_INVENTORY"),
            ([packages("node-pkg", "lang-pkgs")], "UNEXPECTED_RESULT"),
            ([{"Type": "jar", "Class": "lang-pkgs"}], "INVENTORY"),
        ):
            with self.subTest(rows=rows):
                self.raw[1]["Results"] = rows
                with self.assertRaisesRegex(ValueError, reason):
                    self.evaluate()
        self.raw[1]["Results"] = original
        self.vendor.assert_not_called()

    def test_critical_with_and_without_fix(self):
        """Any critical blocks, not just those with published patches."""
        for version in (None, "repair-version"):
            self.raw[1]["Results"][0]["Vulnerabilities"] = [
                {
                    "Severity": "CRITICAL",
                    "FixedVersion": version,
                }
            ]
            with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                self.evaluate()
        self.vendor.assert_not_called()

    def test_vendor_mismatch_and_nonzero_counts_and_unavailable(self):
        """Wrong target, missing feed, or applicable bulletin cannot pass."""
        self.report["image_id"] = IDS["kafka"]
        with self.assertRaisesRegex(ValueError, "FEDORA_SCOPE_MISMATCH"):
            self.evaluate()
        self.report["image_id"] = IDS["connect"]
        for severity in ("Critical", "Important"):
            with self.subTest(severity=severity):
                value = self.report["counts"][severity]
                value["vendor_advisories_with_update"] = 1
                with self.assertRaisesRegex(ValueError, "FEDORA_APPLICABLE"):
                    self.evaluate()
                value["vendor_advisories_with_update"] = 0
        self.vendor.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.evaluate()

    def test_bad_scan_binding_receipt_and_arch(self):
        """Reports from other images or architecture are rejected."""
        different = "sha256:" + "c" * 64
        records = [{"image_id": different}, {"image_id": IDS["connect"]}]
        with self.assertRaisesRegex(ValueError, "TRIVY_RECORD_ID"):
            self.evaluate(records)
        self.raw[1]["Metadata"]["ImageID"] = different
        with self.assertRaisesRegex(ValueError, "IMAGE_ID_CHANGED"):
            self.evaluate()
        self.raw[1]["Metadata"]["ImageID"] = IDS["connect"]
        self.raw[1]["Metadata"]["ImageConfig"]["architecture"] = "arm64"
        with self.assertRaisesRegex(ValueError, "TRIVY_PLATFORM"):
            self.evaluate()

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
        self.report["metadata_updated_utc"] = "1999-01-01T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "METADATA_STALE"):
            self.evaluate()
        del self.db["JavaDB"]
        with self.assertRaises(KeyError):
            self.evaluate()

    def test_rpm_scan_rejects_wrong_engine_id_or_release_before_vendor(self):
        """Check the immutable ref and installed Fedora release first."""
        image = IDS["connect"]
        for replies, reason in (
            ([b"foreign linux/amd64"], "IMAGE_ID_MISMATCH"),
            (
                [
                    (image + " linux/amd64").encode(),
                    b"fedora-release-common\t43\tnoarch\tFedora Project",
                ],
                "MAJOR_VERSION_MISMATCH",
            ),
        ):
            with self.subTest(reason=reason):
                run = Mock(side_effect=replies)
                with self.assertRaisesRegex(ValueError, reason):
                    fedora.examine(run, image)
                self.assertIn(image, run.call_args_list[0].args[0])

    def test_fedora_rejects_malformed_or_incomplete_feed(self):
        """A partial official batch cannot masquerade as zero applicability."""
        rows = ET.Element("updates")
        for value in ("Critical", "Important"):
            update = ET.SubElement(
                rows, "update", status="stable", type="security"
            )
            ET.SubElement(update, "severity").text = value
            ET.SubElement(update, "release").text = "Fedora 44"
            ET.SubElement(update, "id").text = "fixture-" + value
            collection = ET.SubElement(
                ET.SubElement(update, "pkglist"), "collection"
            )
            ET.SubElement(
                collection,
                "package",
                name="fixture",
                arch="noarch",
                version="2",
                release="1",
            )
        inventory = {("fixture", "noarch"): (0, "1", "1")}
        self.assertEqual(
            len(fedora.advisories_for_installed(rows, inventory)), 2
        )
        rows[0].find("severity").text = "Unknown"
        with self.assertRaisesRegex(ValueError, "FEDORA_ADVISORY_SCOPE"):
            fedora.advisories_for_installed(rows, inventory)
        rows.remove(rows[0])
        with self.assertRaisesRegex(
            ValueError, "NO_MATCHING_FEDORA_ADVISORIES"
        ):
            fedora.advisories_for_installed(rows, inventory)


class FedoraCurrentMetadataTest(unittest.TestCase):
    """一次勧告元が示す最新ハッシュだけを許可する。"""

    def file(self, listing=None):
        """合成Metalinkの配布先欄を組み立てる。"""
        node = ET.Element("file")
        urls = ET.SubElement(node, "resources")
        if listing is not None:
            ET.SubElement(urls, "url", protocol="https").text = listing
        return node

    def test_main_current_uses_only_default(self):
        """既定の配送元が最新なら他は取得しない。"""
        payload = b"current"
        with patch.object(fedora, "request", return_value=payload) as fetch:
            self.assertEqual(
                fedora.current_repomd(self.file(), fedora.sha(payload)),
                (fedora.MIRROR, payload),
            )
        fetch.assert_called_once_with(
            fedora.MIRROR + fedora.REPOMD_PATH, 1024**2
        )

    def test_fallback_rechecks_current_hash_and_keeps_origin(self):
        """公式目録にある固定配送元でも最新の完全一致を求める。"""
        fallback = fedora.FALLBACK_MIRROR + fedora.REPOMD_PATH
        node = self.file(fallback)
        with patch.object(
            fedora, "request", side_effect=[b"old", b"new"]
        ) as fetch:
            self.assertEqual(
                fedora.current_repomd(node, fedora.sha(b"new")),
                (fedora.FALLBACK_MIRROR, b"new"),
            )
        self.assertEqual(
            [request.args[0] for request in fetch.call_args_list],
            [fedora.MIRROR + fedora.REPOMD_PATH, fallback],
        )
        with patch.object(fedora, "request", side_effect=[b"old", b"old"]):
            with self.assertRaisesRegex(
                ValueError, "^FEDORA_REPOMD_NOT_CURRENT$"
            ):
                fedora.current_repomd(node, fedora.sha(b"new"))

    def test_metalink_cannot_select_unapproved_origin(self):
        """未知の配布先や類似表記について任意のURL通信をしない。"""
        for listed in (
            None,
            "https://example.invalid/repodata/repomd.xml",
            fedora.FALLBACK_MIRROR + fedora.REPOMD_PATH + "?other=1",
        ):
            with patch.object(fedora, "request", return_value=b"old") as fetch:
                with self.assertRaisesRegex(
                    ValueError, "^FEDORA_REPOMD_NOT_CURRENT$"
                ):
                    fedora.current_repomd(
                        self.file(listed), fedora.sha(b"new")
                    )
                self.assertEqual(fetch.call_count, 1)
