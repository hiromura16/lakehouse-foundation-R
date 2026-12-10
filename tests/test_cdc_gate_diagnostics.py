"""Test fail-closed diagnostics without exposing external evidence content."""

import json
import unittest

from tests.integration.sqlserver import cdc_gate_diagnostics as diagnostic


class GateDiagnosticTest(unittest.TestCase):
    """Untrusted input and exception strings never become log fields."""

    def test_narrowest_scope_and_policy_reason(self):
        """A specific failure keeps exact stable cause and slot."""
        with self.assertRaises(ValueError) as failed:
            with diagnostic.scope("trivy-db-condition", "kafka"):
                with diagnostic.scope("coverage-aggregation", "kafka"):
                    raise ValueError("TRIVY_CRITICAL")
        self.assertEqual(
            diagnostic.failure(failed.exception),
            "CDC_SECURITY_FAILED_STAGE=coverage-aggregation SLOT=kafka "
            "CLASS=ValueError KIND=policy-reject "
            "REASON=TRIVY_CRITICAL",
        )

    def test_raw_exception_payloads_are_classified_not_printed(self):
        """Never expose parse-buffer content, user-derived keys, or stdout."""
        sensitive = "CANARY_UNTRUSTED_PATH_OR_FIELD"
        for error in (
            KeyError(sensitive),
            ValueError(sensitive),
            json.JSONDecodeError(sensitive, sensitive, 0),
            OSError(sensitive),
            RuntimeError(sensitive),
        ):
            with self.subTest(error_type=type(error)):
                result = diagnostic.failure(
                    error, "trivy-result-schema", "kafka"
                )
                self.assertNotIn(sensitive, result)
                self.assertIn("SLOT=kafka", result)
