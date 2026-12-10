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


CRITICAL_PREFIX = "POC_RUNTIME_CRITICAL"
ZERO_RECEIPT = (
    f"{CRITICAL_PREFIX}_DETECTED=0",
    f"{CRITICAL_PREFIX}_ACCEPTED_EXCEPTION=0",
    f"{CRITICAL_PREFIX}_UNACCEPTED=0",
    f"{CRITICAL_PREFIX}=0",
)
LANGUAGE_ROWS = (
    "POC_RUNTIME_LANGUAGE_POSTGRES=OBSERVED",
    "POC_RUNTIME_LANGUAGE_CATALOG=NOT_OBSERVED",
    "POC_RUNTIME_LANGUAGE_STORAGE=OBSERVED",
    "POC_RUNTIME_LANGUAGE_SQLSERVER=NOT_APPLICABLE",
    "POC_RUNTIME_LANGUAGE_TRINO=OBSERVED",
    "POC_RUNTIME_LANGUAGE_NATIVE=OBSERVED",
)
EXCEPTION_RECEIPT = (
    f"{CRITICAL_PREFIX}_DETECTED=1",
    f"{CRITICAL_PREFIX}_ACCEPTED_EXCEPTION=1",
    f"{CRITICAL_PREFIX}_UNACCEPTED=0",
    f"{CRITICAL_PREFIX}_EXCEPTION=CVE-2025-68121",
)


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
        self.assertNotIn("playwright install", generic)
        self.assertNotIn("run.sh --diagnostics", generic)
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

    def verify_scan_receipt(
        self,
        publisher_states,
        *,
        omit=None,
        extra=None,
        status=0,
        details=(),
        counts=ZERO_RECEIPT,
        event="pull_request",
        pr="90",
        languages=LANGUAGE_ROWS,
        trino_os="ASSESSED",
        trino_scope="true",
    ):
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
            "NATIVE",
            "KAFKA",
            "CONNECT",
        )
        rows = [
            f"POC_RUNTIME_IMAGE_{role}=sha256:{'c' * 64}"
            for role in roles
            if role != omit
        ]
        if extra is not None:
            rows.append(f"POC_RUNTIME_IMAGE_{extra}=sha256:{'c' * 64}")
        rows.extend(counts)
        rows.extend(languages)
        if trino_os is not None:
            rows.append(f"POC_RUNTIME_TRINO_OS_COVERAGE={trino_os}")
        rows.append("unexpected synthetic material must never be printed")
        rows.extend(details)
        rows.extend(
            f"POC_RUNTIME_PUBLISHER_{role}={state}"
            for role, state in publisher_states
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
                    "GITHUB_EVENT_NAME": event,
                    "GITHUB_OUTPUT": str(Path(root) / "output"),
                    "CDC_POC_TRINO_OS_SCOPE": trino_scope,
                    "CDC_POC_PR_NUMBER": pr,
                    "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-R",
                },
                timeout=5,
            )

    def test_publisher_signature_observation_is_not_a_mandatory_gate(self):
        observations = [
            ("STORAGE", "PRIOR_VERIFIED_EXACT"),
            ("SQLSERVER", "ATTACHMENT_NOT_VERIFIED"),
            ("TRINO", "NOT_VERIFIED"),
            ("NATIVE", "DERIVED_LOCAL"),
            ("KAFKA", "unrecognized-synthetic-field"),
        ]
        result = self.verify_scan_receipt(observations)
        self.assertEqual(result.returncode, 0, result.stderr)
        for role, state in observations[:-1]:
            self.assertIn(
                f"POC_RUNTIME_PUBLISHER_{role}={state}", result.stdout
            )
        self.assertNotIn("unrecognized-synthetic-field", result.stdout)
        self.assertNotIn("unexpected synthetic material", result.stdout)
        self.assertEqual(self.verify_scan_receipt([]).returncode, 0)

    def test_wrong_runtime_scope_and_failed_scan_remain_blocking(self):
        self.assertNotEqual(
            self.verify_scan_receipt([], omit="TRINO").returncode,
            0,
        )
        self.assertNotEqual(
            self.verify_scan_receipt([], extra="PGADMIN").returncode,
            0,
        )
        self.assertNotEqual(
            self.verify_scan_receipt([], status=1).returncode,
            0,
        )

    def test_approved_exception_reports_true_count_without_legacy_zero(self):
        result = self.verify_scan_receipt([], counts=EXCEPTION_RECEIPT)
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in EXCEPTION_RECEIPT:
            self.assertIn(line, result.stdout.splitlines())
        self.assertNotIn(f"{CRITICAL_PREFIX}=0", result.stdout.splitlines())
        for event, pr in (("push", "90"), ("pull_request", "91")):
            result = self.verify_scan_receipt(
                [], counts=EXCEPTION_RECEIPT, event=event, pr=pr
            )
            self.assertNotEqual(result.returncode, 0)

    def test_language_observations_are_exact_and_complete(self):
        """Publish the catalog's unknown, never invent full coverage."""
        result = self.verify_scan_receipt([])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(LANGUAGE_ROWS[1], result.stdout.splitlines())
        for languages in (
            LANGUAGE_ROWS[1:],
            (*LANGUAGE_ROWS, LANGUAGE_ROWS[1]),
            (*LANGUAGE_ROWS, "POC_RUNTIME_LANGUAGE_PGADMIN=OBSERVED"),
            ("POC_RUNTIME_LANGUAGE_POSTGRES=INVALID", *LANGUAGE_ROWS[1:]),
        ):
            with self.subTest(languages=languages):
                result = self.verify_scan_receipt([], languages=languages)
                self.assertNotEqual(result.returncode, 0)

    def test_duplicate_incomplete_and_mismatching_counts_block(self):
        receipts = (
            (*EXCEPTION_RECEIPT, EXCEPTION_RECEIPT[0]),
            (*EXCEPTION_RECEIPT, EXCEPTION_RECEIPT[1]),
            (*EXCEPTION_RECEIPT, EXCEPTION_RECEIPT[2]),
            (*EXCEPTION_RECEIPT, EXCEPTION_RECEIPT[3]),
            (*EXCEPTION_RECEIPT, ZERO_RECEIPT[-1]),
            (*EXCEPTION_RECEIPT, f"{CRITICAL_PREFIX}_DETECTED=2"),
            (*EXCEPTION_RECEIPT, f"{CRITICAL_PREFIX}_EXCEPTION=CVE-0"),
            (ZERO_RECEIPT[0], *EXCEPTION_RECEIPT[1:]),
            EXCEPTION_RECEIPT[:-1],
            (*EXCEPTION_RECEIPT[:-1], f"{CRITICAL_PREFIX}_EXCEPTION=CVE-0"),
            (ZERO_RECEIPT[-1],),
        )
        for counts in receipts:
            with self.subTest(counts=counts):
                result = self.verify_scan_receipt([], counts=counts)
                self.assertNotEqual(result.returncode, 0)

    def test_trino_os_gap_requires_explicit_scope_and_observed_language(self):
        for options, expected in (
            ({"trino_os": "NOT_ASSESSED"}, 0),
            ({"trino_os": "NOT_ASSESSED", "trino_scope": "false"}, 1),
            ({"trino_os": "NOT_ASSESSED", "pr": "91"}, 1),
            ({"trino_os": "NOT_ASSESSED", "pr": "94"}, 0),
            (
                {"trino_os": "NOT_ASSESSED", "pr": "94", "event": "push"},
                1,
            ),
            ({"trino_os": "UNKNOWN"}, 1),
            ({"trino_os": None}, 1),
        ):
            with self.subTest(options=options):
                self.assertEqual(
                    self.verify_scan_receipt([], **options).returncode,
                    expected,
                )

    def test_pr94_never_accepts_pr90_critical_exception(self):
        result = self.verify_scan_receipt(
            [],
            pr="94",
            counts=EXCEPTION_RECEIPT,
            trino_os="NOT_ASSESSED",
        )
        self.assertNotEqual(result.returncode, 0)

    def test_failed_scan_exposes_bare_failure_code_only(self):
        """失敗の固定コードのみ公開し、報告本文やパスは公開しない。"""
        result = self.verify_scan_receipt(
            [],
            status=1,
            details=(
                "POC_RUNTIME_SCAN_REPORT_SCHEMA",
                "POC_RUNTIME_SCAN_REPORT_SCHEMA=sample-untrusted-value",
                "POC_RUNTIME_SCAN_REPORT_SCHEMA /fixture/internal/report",
            ),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "POC_RUNTIME_SCAN_REPORT_SCHEMA", result.stdout.splitlines()
        )
        self.assertIn("CDC_POC_RUNTIME_SCAN_FAILED", result.stderr)
        self.assertNotIn("sample-untrusted-value", result.stdout)
        self.assertNotIn("/fixture/internal/report", result.stdout)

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
                "TRINO_OS": "ASSESSED",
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

    def test_aggregate_discloses_accepted_trino_os_gap(self):
        result, summary = self.stage_result(
            TRINO_OS="NOT_ASSESSED", CDC_POC_TRINO_OS_SCOPE="true"
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("Trino OSは未評価", summary)
        self.assertIn("NOT_ASSESSED", summary)
        result, _ = self.stage_result(TRINO_OS="NOT_ASSESSED")
        self.assertNotEqual(result.returncode, 0)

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
