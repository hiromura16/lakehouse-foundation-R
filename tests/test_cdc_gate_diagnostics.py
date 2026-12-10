"""Test fail-closed diagnostics without exposing external evidence content."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.integration.sqlserver import cdc_fedora_reviewed_lock as lock
from tests.integration.sqlserver import cdc_gate_diagnostics as diagnostic


class GateDiagnosticTest(unittest.TestCase):
    """Untrusted input and exception strings never become log fields."""

    def test_narrowest_scope_and_policy_reason(self):
        """A specific failure keeps exact stable cause and slot."""
        with self.assertRaises(ValueError) as failed:
            with diagnostic.scope("advisory-evaluation", "connect"):
                with diagnostic.scope("fedora-rpm-verify", "connect"):
                    raise ValueError("FEDORA_IMAGE_ID_MISMATCH")
        self.assertEqual(
            diagnostic.failure(failed.exception),
            "CDC_SECURITY_FAILED_STAGE=fedora-rpm-verify SLOT=connect "
            "CLASS=ValueError KIND=malformed-evidence "
            "REASON=FEDORA_IMAGE_ID_MISMATCH",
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


class FedoraReviewedLockTest(unittest.TestCase):
    """A checked-in lock must agree with real build and key policy inputs."""

    def test_main_inputs_shape_and_count(self):
        """Check all known update rows without contacting the network."""
        self.assertEqual(lock.verify(), {"rpm_count": 9, "advisory_count": 5})

    def test_curl_pair_has_one_exact_predecessor_and_target(self):
        """公式curl更新は二つのRPMを同じ有限の版境界で扱う。"""
        rows = (lock.BASE / "fedora-rpms.lock").read_text().splitlines()
        self.assertEqual(
            [row for row in rows if row.split("|")[0] in {"curl", "libcurl"}],
            [
                "curl|0|8.18.0-14.fc44|8.18.0-16.fc44",
                "libcurl|0|8.18.0-14.fc44|8.18.0-16.fc44",
            ],
        )

    def test_libcurl_dependency_has_one_exact_predecessor_and_target(self):
        """libcurlが要求する上流依存も許可した有限の版で照合する。"""
        rows = (lock.BASE / "fedora-rpms.lock").read_text().splitlines()
        self.assertEqual(
            [row for row in rows if row.startswith("libnghttp3|")],
            ["libnghttp3|0|1.18.0-1.fc44|1.19.0-1.fc44"],
        )

    def test_java_triplet_has_one_exact_predecessor_and_target(self):
        """固定Connectの実測元版と署名済み最終版を照合する。"""
        rows = (lock.BASE / "fedora-rpms.lock").read_text().splitlines()
        previous = ".".join(("25", "0", "4", "1", "1"))
        fixed = ".".join(("25", "0", "5", "1", "2"))
        self.assertEqual(
            [row for row in rows if row.startswith("java-25-openjdk")],
            [
                f"java-25-openjdk{suffix}|1|"
                f"{previous}-1.1.fc44|{fixed}-1.1.fc44"
                for suffix in ("", "-crypto-adapter", "-headless")
            ],
        )

    def test_typed_version_segments_preserve_exact_provenance(self):
        """Compare numeric-looking version and release text, not integers."""
        for field, value, expected in (
            ("version", ["25", "00", "5", "1", "2"], "RPM_BINDING"),
            ("release", ["1", "1", "fc45"], "RPM_BINDING"),
            ("version", ["25", 0, "5", "1", "2"], "SCHEMA"),
            ("version", ["25", "0.5", "1", "2"], "SCHEMA"),
        ):
            with (
                self.subTest(field=field, value=value),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory)
                for filename in (
                    "fedora-reviewed-rpms.json",
                    "fedora-rpms.lock",
                    "connect.Dockerfile",
                    "verify-fedora-rpms.sh",
                ):
                    shutil.copyfile(lock.BASE / filename, base / filename)
                p = base / "fedora-reviewed-rpms.json"
                data = json.loads(p.read_text(encoding="ascii"))
                data["rpms"][0]["fixed"][field] = value
                p.write_text(json.dumps(data), encoding="ascii")
                with self.assertRaisesRegex(
                    ValueError, "FEDORA_LOCK_" + expected
                ):
                    lock.verify(base)

    def test_public_signer_references_are_exact_and_bound(self):
        """Reject alternate paths, field names, or verifier digests."""
        for field, replacement in (
            ("source", "../verify-fedora-rpms.sh"),
            ("fingerprint_assignment", "anything"),
            ("key_file_sha256_assignment", "keys"),
            ("verifier_digest", "0" * 64),
        ):
            with (
                self.subTest(field=field),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory)
                for filename in (
                    "fedora-reviewed-rpms.json",
                    "fedora-rpms.lock",
                    "connect.Dockerfile",
                    "verify-fedora-rpms.sh",
                ):
                    shutil.copyfile(lock.BASE / filename, base / filename)
                p = base / "fedora-reviewed-rpms.json"
                data = json.loads(p.read_text(encoding="ascii"))
                data["public_signer"][field] = replacement
                p.write_text(json.dumps(data), encoding="ascii")
                with self.assertRaisesRegex(
                    ValueError, "FEDORA_LOCK_SIGNING_KEY"
                ):
                    lock.verify(base)

    def test_public_signer_parser_rejects_multiple_or_nonliteral_values(self):
        """Reject shell expansion, an extra assignment, and short hex."""
        for value in (
            "  sha=abcd",
            "  sha=$(some_command)",
            f"  sha={'a' * 64}\n  sha={'b' * 64}",
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(
                    ValueError, "FEDORA_LOCK_SIGNING_KEY"
                ):
                    lock.public_pin(value, "sha", lock.HEX)

    def test_drift_is_fail_closed(self):
        """Reject drift in actual input hash, NEVRA, signer or provenance."""
        fixtures = (
            "fedora-reviewed-rpms.json",
            "fedora-rpms.lock",
            "connect.Dockerfile",
            "verify-fedora-rpms.sh",
        )
        for filename, change, reason in (
            (
                fixtures[0],
                lambda x: x.replace(
                    '"expected_rpm_count": 9', '"expected_rpm_count": true'
                ),
                "COUNT",
            ),
            (
                fixtures[0],
                lambda x: x.replace("CVE-2026-92391", "unverified"),
                "SCHEMA",
            ),
            (
                fixtures[1],
                lambda x: x.replace("1.22.3-1.fc44", "1.22.4-1.fc44"),
                "RPM_BINDING",
            ),
            (
                fixtures[2],
                lambda x: x.replace("sha256:5713", "sha256:5714"),
                "RPM_BINDING",
            ),
            (
                fixtures[3],
                lambda x: x.replace("fingerprint=36f6", "fingerprint=46f6"),
                "SIGNING_KEY",
            ),
        ):
            with (
                self.subTest(file=filename),
                tempfile.TemporaryDirectory() as directory,
            ):
                base = Path(directory)
                for name in fixtures:
                    shutil.copyfile(lock.BASE / name, base / name)
                p = base / filename
                p.write_text(
                    change(p.read_text(encoding="utf-8")), encoding="utf-8"
                )
                with self.assertRaisesRegex(
                    ValueError, "FEDORA_LOCK_" + reason
                ):
                    lock.verify(base)
