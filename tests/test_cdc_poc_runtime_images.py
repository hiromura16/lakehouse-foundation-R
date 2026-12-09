"""Check strict PoC image-scope and exact digest evidence without Docker."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.integration.sqlserver import cdc_poc_runtime_images as poc


class RuntimeContractTest(unittest.TestCase):
    """Require finite image scope and fail on missing security data."""

    def setUp(self):
        """Provide exact synthetic config and manifest rows."""
        self.project = "generic-cdc-e2e-123-2"
        self.ident = "sha256:" + "a" * 64
        self.rows = {
            slot: {"reference": ref, "manifest": self.ident}
            for slot, ref in poc.EXTERNAL.items()
        }
        for slot in ("native", "kafka", "connect"):
            self.rows[slot] = {"reference": slot, "manifest": self.ident}
        self.config = {"services": {}}
        for service in poc.SCOPE:
            self.config["services"][service] = {
                "image": poc.expected_image(service, self.project, self.rows)
            }

    def test_registry_alias_changes_not_content_or_origin(self):
        """Canonical Hub spellings agree, unlike a different digest or host."""
        digest = self.ident
        canonical = poc.canonical
        self.assertEqual(
            canonical(f"postgres:tag@{digest}"),
            canonical(f"registry-1.docker.io/library/postgres@{digest}"),
        )
        self.assertNotEqual(
            canonical(f"quay.io/other/postgres:tag@{digest}"),
            canonical(f"postgres:tag@{digest}"),
        )
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_REF_DIGEST"):
            canonical("postgres:tag")

    def test_only_expected_closed_dependency_graph(self):
        """Missing expected service, new dependency and rebuild fail closed."""
        with patch.object(poc, "engine_image", return_value=self.ident):
            poc.check_compose(
                self.project, "diagnostics", self.rows, self.config
            )
            data = self.config["services"]["catalog"]
            data["depends_on"] = {"outside": {}}
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_UNAPPROVED_SERVICE"
            ):
                poc.check_compose(self.project, "base", self.rows, self.config)
            del data["depends_on"]
            data["pull_policy"] = "build"
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_UNAPPROVED_SERVICE"
            ):
                poc.check_compose(self.project, "base", self.rows, self.config)
            self.config["services"].pop("catalog")
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_SERVICE_MISSING"
            ):
                poc.check_compose(self.project, "base", self.rows, self.config)

    def test_same_service_different_content_not_accepted(self):
        """Do not let correct-looking names replace a distinct digest."""
        self.config["services"]["catalog"]["image"] = (
            "quay.io/lakekeeper/catalog@" + self.ident
        )
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_SERVICE_REF"):
            poc.check_compose(self.project, "base", self.rows, self.config)

    def test_scan_denies_critical_missing_os_and_missing_role_inventory(self):
        """An absent inventory or any Critical result never becomes zero."""
        counts = {
            severity: {"fix_available": 0, "no_fix_listed": 0}
            for severity in ("CRITICAL", "HIGH")
        }
        record = {
            "image_id": self.ident,
            "os_scanned": True,
            "os": "alpine",
            "counts": {"alpine": counts, "gobinary": counts},
        }
        raw = {
            "Metadata": {
                "ImageID": self.ident,
                "OS": {"Family": "alpine"},
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
            },
            "Results": [
                {
                    "Type": "alpine",
                    "Class": "os-pkgs",
                    "Packages": [{"Name": "base"}],
                },
                {
                    "Type": "gobinary",
                    "Class": "lang-pkgs",
                    "Packages": [{"Name": "lang"}],
                },
            ],
        }
        poc.require_report("postgres", record, self.ident, raw)
        for bucket in counts["CRITICAL"]:
            counts["CRITICAL"][bucket] = 1
            with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                poc.require_report("postgres", record, self.ident, raw)
            counts["CRITICAL"][bucket] = 0
        for role in ("storage", "native", "trino", "pgadmin", "catalog"):
            if role == "storage":
                raw["Results"][1]["Packages"] = []
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_SCAN_COVERAGE"
            ):
                poc.require_report(role, record, self.ident, raw)
        record["os_scanned"] = False
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_SCAN_COVERAGE"):
            poc.require_report("postgres", record, self.ident, raw)

    def test_runtime_scan_diagnostics_never_reveal_raw_errors(self):
        """Classify private process/result failures without allowing them."""

        with TemporaryDirectory() as directory:
            path = Path(directory) / "scan.json"
            for failure, reason in (
                ("TimeoutExpired", "PROCESS_TIMEOUT"),
                ("CalledProcessError", "PROCESS_EXIT"),
                ("JSONDecodeError", "RESULT_JSON"),
                ("hidden secret", "RESULT_ERROR"),
            ):
                with self.subTest(failure=failure):
                    with self.assertRaisesRegex(
                        ValueError, f"^POC_RUNTIME_SCAN_{reason}$"
                    ):
                        poc.validate_scan_record(
                            "postgres",
                            self.ident,
                            {"error": failure},
                            path,
                            Mock(),
                        )
            with self.assertRaisesRegex(ValueError, "RECORD_MISSING"):
                poc.validate_scan_record(
                    "postgres", self.ident, {}, path, Mock()
                )
            path.write_text("{}")
            for failure, reason in (
                ("IMAGE_ID_CHANGED", "IMAGE_ID_CHANGED"),
                ("IMAGE_SCAN_SEVERITY_UNEXPECTED", "SEVERITY_UNEXPECTED"),
                ("hidden secret", "RESULT_ERROR"),
            ):
                with self.subTest(failure=failure):
                    with self.assertRaisesRegex(
                        ValueError, f"^POC_RUNTIME_SCAN_{reason}$"
                    ):
                        poc.validate_scan_record(
                            "postgres",
                            self.ident,
                            {"error": "ValueError"},
                            path,
                            Mock(side_effect=ValueError(failure)),
                        )
            with self.assertRaisesRegex(ValueError, "RECORD_MISMATCH"):
                poc.validate_scan_record(
                    "postgres",
                    self.ident,
                    {"error": "ValueError"},
                    path,
                    Mock(return_value={}),
                )

    def test_container_labels_bind_exact_service_and_project(self):
        """An arbitrary same-image container cannot satisfy acceptance."""
        for owner, role, ident in (
            (self.project, "catalog", self.ident),
            (self.project + "0", "catalog", self.ident),
            (self.project, "catalog-migrate", self.ident),
            (self.project, "catalog", "sha256:" + "b" * 64),
        ):
            raw = "\n".join(json.dumps(v) for v in (ident, owner, role))
            with patch.object(poc, "run", return_value=raw.encode()):
                argv = self.project, "catalog", "f" * 20, self.rows
                if (owner, role, ident) == (
                    self.project,
                    "catalog",
                    self.ident,
                ):
                    poc.verify_container(*argv)
                else:
                    with self.assertRaisesRegex(
                        ValueError, "POC_RUNTIME_CONTAINER_IMAGE"
                    ):
                        poc.verify_container(*argv)

    def test_derived_security_receipt_requires_exact_checkout_and_ids(self):
        """No missing/different/unchecked Kafka or Connect evidence allowed."""
        sha = "f" * 40
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            proof = directory / "poc-derived-security.json"
            evidence = {
                "checkout": sha,
                "manifests": {"kafka": self.ident, "connect": self.ident},
            }

            def resolve(_archive, slot):
                return self.rows[slot]

            with patch.object(poc, "derived", side_effect=resolve):
                with self.assertRaises(OSError):
                    poc.verified_pair(directory, sha)
                proof.write_text(json.dumps(evidence))
                proof.chmod(0o600)
                self.assertEqual(
                    set(poc.verified_pair(directory, sha)),
                    {"kafka", "connect"},
                )
                with self.assertRaisesRegex(
                    ValueError, "POC_RUNTIME_DERIVED_RECEIPT"
                ):
                    poc.verified_pair(directory, "e" * 40)
                evidence["manifests"]["connect"] = "sha256:" + "b" * 64
                proof.write_text(json.dumps(evidence))
                with self.assertRaisesRegex(
                    ValueError, "POC_RUNTIME_DERIVED_RECEIPT"
                ):
                    poc.verified_pair(directory, sha)

    def test_no_hosted_environment_fails_before_docker(self):
        """The entry check cannot target a shared Docker environment."""
        with (
            patch.dict(poc.os.environ, {}, clear=True),
            patch.object(poc, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "POC_RUNTIME_HOSTED_ONLY"):
                poc.hosted()
            run.assert_not_called()

    def test_native_build_inputs_are_pinned(self):
        """No mutable or additional Dockerfile image crosses the scope."""
        source = (poc.gate.ROOT / "native/Dockerfile").read_text()
        poc.check_native_inputs(source)
        for variant in (
            source.replace(poc.NATIVE_PYTHON, "python:latest"),
            source.replace(poc.NATIVE_BUILD_UV, "uv:latest"),
            source + "\nCOPY --from=unrelated:latest /x /x\n",
        ):
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_NATIVE_INPUTS"
            ):
                poc.check_native_inputs(variant)

    def test_publisher_status_is_exact_and_not_a_universal_pass(self):
        """Neither a different pin nor attachment is confirmed evidence."""
        expected_source, expected_id, _ = poc.PUBLISHER_EVIDENCE["storage"]
        storage = self.rows["storage"]
        storage["manifest"] = expected_id
        self.assertTrue(storage["reference"].endswith("@" + expected_source))
        self.assertEqual(
            poc.publisher_evidence("storage", storage), "PRIOR_VERIFIED_EXACT"
        )
        storage["manifest"] = self.ident
        self.assertEqual(
            poc.publisher_evidence("storage", storage), "NOT_VERIFIED"
        )
        storage["manifest"] = expected_id
        storage["reference"] = storage["reference"].split("@")[0] + (
            "@" + self.ident
        )
        self.assertEqual(
            poc.publisher_evidence("storage", storage), "NOT_VERIFIED"
        )
        sqlserver = self.rows["sqlserver"]
        sqlserver["manifest"] = poc.PUBLISHER_EVIDENCE["sqlserver"][1]
        self.assertEqual(
            poc.publisher_evidence("sqlserver", sqlserver),
            "ATTACHMENT_NOT_VERIFIED",
        )
        self.assertEqual(
            poc.publisher_evidence("trino", self.rows["trino"]), "NOT_VERIFIED"
        )
        for slot in ("native", "kafka", "connect"):
            self.assertEqual(
                poc.publisher_evidence(slot, self.rows[slot]), "DERIVED_LOCAL"
            )

    def test_optional_diagnostics_requires_scanned_pgadmin(self):
        """Core scan does not contain pgAdmin; diagnostics never borrow it."""
        base = poc.expected_slots("base")
        self.assertEqual(len(base), 8)
        self.assertNotIn("pgadmin", base)
        self.assertEqual(poc.expected_slots("diagnostics"), base | {"pgadmin"})
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_RECEIPT_SCOPE"):
            poc.expected_slots("other")
        self.rows.pop("pgadmin")
        with patch.object(poc, "engine_image", return_value=self.ident):
            poc.check_compose(self.project, "base", self.rows, self.config)
            with self.assertRaisesRegex(
                ValueError, "POC_RUNTIME_DIAGNOSTIC_SCOPE"
            ):
                poc.check_compose(
                    self.project, "diagnostics", self.rows, self.config
                )
