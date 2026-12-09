"""Check strict PoC image-scope and exact digest evidence without Docker."""

import unittest
from unittest.mock import patch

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

    def test_scan_denies_both_critical_buckets_and_missing_os(self):
        """An absent inventory or any Critical result never becomes zero."""
        counts = {
            severity: {"fix_available": 0, "no_fix_listed": 0}
            for severity in ("CRITICAL", "HIGH")
        }
        record = {
            "image_id": self.ident,
            "os_scanned": True,
            "counts": {"debian": counts},
        }
        poc.require_report(record, self.ident)
        for bucket in counts["CRITICAL"]:
            counts["CRITICAL"][bucket] = 1
            with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
                poc.require_report(record, self.ident)
            counts["CRITICAL"][bucket] = 0
        record["os_scanned"] = False
        with self.assertRaisesRegex(ValueError, "POC_RUNTIME_SCAN_COVERAGE"):
            poc.require_report(record, self.ident)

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
