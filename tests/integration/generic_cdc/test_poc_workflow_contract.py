"""PoCの3段階と公開できるCI結果だけをローカルで検査する。"""

from __future__ import annotations

import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
GENERIC = WORKFLOWS / "generic-cdc-e2e.yml"
VALIDATE = WORKFLOWS / "validate.yml"


class PoCWorkflowContractTest(unittest.TestCase):
    """外部接続なしでCIの構造と結果集約を検査する。"""

    def test_shared_source_runner_and_no_generic_artifact(self):
        generic = GENERIC.read_text(encoding="utf-8")
        validate = VALIDATE.read_text(encoding="utf-8")
        self.assertIn("uses: ./.github/workflows/validate.yml", generic)
        self.assertIn("generic-cdc-poc: true", generic)
        self.assertIn("workflow_call:", validate)
        self.assertIn("name: 品質 / Validate public source", validate)
        self.assertIn("\n  source:\n", validate)
        self.assertIn("'standalone' }}-", validate)
        self.assertIn("needs: source-quality", generic)
        self.assertIn("needs: [source-quality, synthetic]", generic)
        self.assertIn("contents: read", generic)
        self.assertIn("persist-credentials: false", generic)
        self.assertNotIn("continue-on-error:", generic)
        self.assertNotIn("pull_request_target", generic)
        self.assertNotIn("actions/upload-artifact", generic)
        self.assertNotIn("actions/download-artifact", generic)
        self.assertEqual(generic.count("--poc-runtime-receipt"), 1)
        self.assertLess(
            generic.index("--poc-runtime-receipt"),
            generic.index(
                "-m tests.integration.sqlserver.cdc_poc_runtime_images"
            ),
        )
        self.assertLess(
            generic.index("id: build-oci"),
            generic.index("id: security-minimum"),
        )
        self.assertLess(
            generic.index("id: security-minimum"),
            generic.index("id: cdc-e2e"),
        )

    def verify_scan_receipt(self, signatures, *, omit=None, status=0):
        workflow = GENERIC.read_text(encoding="utf-8")
        gate = workflow.split("          # 公開できる固定列挙", 1)[1]
        gate = gate.split("\n      - name: cdc-e2e / Edge", 1)[0]
        body = textwrap.dedent(gate.split("\n", 1)[1])
        roles = (
            "POSTGRES",
            "CATALOG",
            "STORAGE",
            "SQLSERVER",
            "TRINO",
            "PGADMIN",
            "NATIVE",
            "KAFKA",
            "CONNECT",
        )
        rows = [
            f"POC_RUNTIME_IMAGE_{role}=sha256:{'c' * 64}"
            for role in roles
            if role != omit
        ]
        rows.append("POC_RUNTIME_CRITICAL=0")
        rows.append("unexpected synthetic material must never be printed")
        rows.extend(
            f"POC_RUNTIME_UPSTREAM_OCI_SIGNATURES={state}"
            for state in signatures
        )
        with tempfile.TemporaryDirectory() as root:
            report = Path(root) / "report"
            report.write_text("\n".join(rows) + "\n", encoding="utf-8")
            return subprocess.run(
                ["bash", "-c", "set -Eeuo pipefail\n" + body],
                check=False,
                capture_output=True,
                text=True,
                env={
                    "PATH": os.defpath,
                    "scan_status": str(status),
                    "result": str(report),
                },
                timeout=5,
            )

    def test_mandatory_signature_only_passes_with_complete_unique_proof(self):
        trusted = self.verify_scan_receipt(["VERIFIED"])
        self.assertEqual(trusted.returncode, 0, trusted.stderr)
        self.assertNotIn("unexpected synthetic material", trusted.stdout)
        for states in (
            (),
            ("NOT_VERIFIED",),
            ("VERIFIED", "VERIFIED"),
            ("VERIFIED", "NOT_VERIFIED"),
        ):
            with self.subTest(states=states):
                result = self.verify_scan_receipt(states)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CDC_POC_OCI_SIGNATURE_REQUIRED", result.stderr)

    def test_missing_runtime_scope_and_scan_failure_remain_blocking(self):
        self.assertNotEqual(
            self.verify_scan_receipt(["VERIFIED"], omit="TRINO").returncode,
            0,
        )
        self.assertNotEqual(
            self.verify_scan_receipt(["VERIFIED"], status=1).returncode,
            0,
        )

    def stage_result(self, **overrides):
        workflow = GENERIC.read_text(encoding="utf-8")
        gate = workflow.split("\n  gate-results:\n", 1)[1]
        script = textwrap.dedent(gate.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as root:
            summary = Path(root) / "summary"
            environment = {
                "PATH": os.defpath,
                "GITHUB_STEP_SUMMARY": str(summary),
                "SOURCE_QUALITY": "success",
                "OCI_BUILD": "success",
                "SECURITY_MINIMUM": "success",
                "CDC_E2E": "success",
                "CLEANUP": "success",
                "RUNTIME_JOB": "success",
                **overrides,
            }
            result = subprocess.run(
                ["bash", "-c", script],
                check=False,
                capture_output=True,
                text=True,
                env=environment,
                timeout=5,
            )
            return result, summary.read_text(encoding="utf-8")

    def test_success_reports_all_three_stages_and_cleanup(self):
        result, summary = self.stage_result()
        self.assertEqual(result.returncode, 0, result.stderr)
        for stage in ("source-quality", "security-minimum", "cdc-e2e"):
            self.assertIn(f"| {stage} | success |", summary)
        self.assertIn("CDC_POC_CLEANUP=success\n", result.stdout)

    def test_failed_security_and_skipped_e2e_are_distinct(self):
        result, summary = self.stage_result(
            OCI_BUILD="failure",
            SECURITY_MINIMUM="skipped",
            CDC_E2E="skipped",
            RUNTIME_JOB="failure",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("| security-minimum | failure |", summary)
        self.assertIn("| cdc-e2e | not-run |", summary)

    def test_earlier_source_failure_cannot_pass_the_gate(self):
        result, summary = self.stage_result(
            SOURCE_QUALITY="failure",
            OCI_BUILD="",
            SECURITY_MINIMUM="",
            CDC_E2E="",
            CLEANUP="",
            RUNTIME_JOB="skipped",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("| source-quality | failure |", summary)
        self.assertIn("| security-minimum | not-run |", summary)
        self.assertIn("| cdc-e2e | not-run |", summary)

    def test_cleanup_failure_blocks_success_and_rejects_unknown_output(self):
        result, summary = self.stage_result(
            CLEANUP="synthetic-unrecognized-status",
            RUNTIME_JOB="failure",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("| cdc-e2e | failure |", summary)
        self.assertIn("CDC_POC_CLEANUP=unknown\n", result.stdout)
        self.assertNotIn("synthetic-unrecognized-status", summary)


if __name__ == "__main__":
    unittest.main()
