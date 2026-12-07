"""Allow-listed diagnostics for the isolated CDC security workflow."""

import json
import subprocess
import urllib.error
import xml.etree.ElementTree as ET
from contextlib import contextmanager

STAGES = frozenset(
    {
        "runner",
        "verified-oci",
        "trivy-db-condition",
        "trivy-result-schema",
        "coverage-aggregation",
        "fedora-lock-parse",
        "fedora-rpm-verify",
        "advisory-evaluation",
    }
)
SLOTS = frozenset({"kafka", "connect", "pair", "none"})
POLICY = frozenset(
    {
        "HOSTED_ONLY",
        "RUNNER_OWNERSHIP",
        "CHECKOUT_DRIFT",
        "ENGINE_TARGET_NOT_AMD64_MANIFEST",
        "TRIVY_CRITICAL",
        "FEDORA_APPLICABLE_UPDATE_OR_BAD_COUNT",
        "TRIVY_DATABASE_EXPIRED",
        "SECURITY_METADATA_STALE",
        "TRIVY_JAR_INVENTORY_MISSING",
        "KAFKA_OS_COVERAGE_MISSING",
        "CONNECT_UNEXPECTED_OS_COVERAGE",
        "FEDORA_REPOMD_NOT_CURRENT",
        "TRIVY_VERSION_MISMATCH",
    }
)
EVIDENCE = frozenset(
    {
        "OCI_RECEIPT",
        "SCAN_INVENTORY_MISMATCH",
        "SCAN_SLOT_OR_IMAGE_ID",
        "TRIVY_RECORD_ID",
        "TRIVY_RAW_RESULT_MISSING",
        "TRIVY_RAW_RESULT_SCHEMA",
        "TRIVY_RECORD_DRIFT",
        "TRIVY_PLATFORM",
        "TRIVY_OS_VERSION",
        "TRIVY_INVENTORY_MISSING",
        "TRIVY_INVALID_VULNERABILITIES",
        "TRIVY_UNEXPECTED_RESULT",
        "TRIVY_DATABASE_SCHEMA",
        "TRIVY_DB_TIMESTAMP_MISSING",
        "TRIVY_RESULT_CLASS",
        "TRIVY_COUNT_SHAPE",
        "FEDORA_SCOPE_MISMATCH",
        "FEDORA_INVENTORY_MISSING",
        "FEDORA_COUNTS_MISSING",
        "IMAGE_ID_CHANGED",
        "IMAGE_SCAN_SEVERITY_UNEXPECTED",
        "FEDORA_IMAGE_ID_INVALID",
        "FEDORA_IMAGE_ID_MISMATCH",
        "FEDORA_MAJOR_VERSION_MISMATCH",
        "UNEXPECTED_METADATA_REDIRECT",
        "TLS_REQUIRED",
        "METADATA_READ_LIMIT",
        "MISSING_REPOMD",
        "CURRENT_METADATA_CHECKSUM_REQUIRED",
        "UPDATEINFO_MISSING",
        "UNEXPECTED_UPDATEINFO_PATH",
        "UPDATEINFO_SIZE_LIMIT",
        "UPDATEINFO_COMPRESSED_MISMATCH",
        "UPDATEINFO_CONTENT_MISMATCH",
        "UPDATEINFO_XML_ROOT",
        "UNEXPECTED_RPM_FIELD",
        "AMBIGUOUS_INSTALLED_RPM",
        "FEDORA_RPM_INVENTORY_EMPTY",
        "FEDORA_ADVISORY_TYPE",
        "FEDORA_ADVISORY_SCOPE",
        "FEDORA_ADVISORY_ID_MISSING",
        "FEDORA_ADVISORY_PACKAGES_MISSING",
        "FEDORA_ADVISORY_PACKAGE_KEY",
        "UNEXPECTED_ADVISORY_EVR",
        "NO_MATCHING_FEDORA_ADVISORIES",
        "UNEXPECTED_COMPARISON_EVR",
        "RPM_NATIVE_COMPARISON_FAILED",
        "FEDORA_LOCK_SCHEMA",
        "FEDORA_LOCK_COUNT",
        "FEDORA_LOCK_RPM_BINDING",
        "FEDORA_LOCK_SIGNING_KEY",
    }
)
KNOWN_TYPES = frozenset(
    {
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        json.JSONDecodeError,
        ET.ParseError,
        UnicodeDecodeError,
        OSError,
        FileNotFoundError,
        PermissionError,
        TimeoutError,
        urllib.error.HTTPError,
        urllib.error.URLError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    }
)
MALFORMED = frozenset(
    {
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        json.JSONDecodeError,
        ET.ParseError,
        UnicodeDecodeError,
    }
)


@contextmanager
def scope(stage, slot="none"):
    """Attach the narrowest fixed scope without recasting errors."""
    if stage not in STAGES or slot not in SLOTS:
        raise RuntimeError("Invalid diagnostic scope")
    try:
        yield
    except Exception as error:
        if not hasattr(error, "_cdc_diagnostic_scope"):
            error._cdc_diagnostic_scope = (stage, slot)
        raise


def failure(error, stage="runner", slot="none"):
    """Emit only fixed diagnostic vocabulary, never raw exception content."""
    stage, slot = getattr(error, "_cdc_diagnostic_scope", (stage, slot))
    stage = stage if stage in STAGES else "runner"
    slot = slot if slot in SLOTS else "none"
    kind = type(error)
    reason = (
        error.args[0]
        if kind is ValueError
        and len(error.args) == 1
        and type(error.args[0]) is str
        else None
    )
    if reason in POLICY:
        classification = "policy-reject"
    elif reason in EVIDENCE:
        classification = "malformed-evidence"
    elif kind in MALFORMED:
        classification, reason = "malformed-evidence", "INVALID_INPUT"
    elif isinstance(error, (OSError, subprocess.SubprocessError)):
        classification, reason = "input-unavailable", "INPUT_OR_TOOL_FAILED"
    else:
        classification, reason = "internal", "UNCLASSIFIED_ERROR"
    safe_type = kind.__name__ if kind in KNOWN_TYPES else "Unclassified"
    return (
        f"CDC_SECURITY_FAILED_STAGE={stage} SLOT={slot} "
        f"CLASS={safe_type} KIND={classification} REASON={reason}"
    )
