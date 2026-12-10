"""Allow-listed diagnostics for the isolated CDC security workflow."""

import json
import subprocess
from contextlib import contextmanager

STAGES = frozenset(
    {
        "runner",
        "verified-oci",
        "trivy-db-condition",
        "trivy-result-schema",
        "coverage-aggregation",
        "poc-derived-receipt",
    }
)
SLOTS = frozenset({"kafka", "none"})
POLICY = frozenset(
    {
        "HOSTED_ONLY",
        "RUNNER_OWNERSHIP",
        "CHECKOUT_DRIFT",
        "ENGINE_TARGET_NOT_AMD64_MANIFEST",
        "TRIVY_CRITICAL",
        "TRIVY_DATABASE_EXPIRED",
        "SECURITY_METADATA_STALE",
        "TRIVY_JAR_INVENTORY_MISSING",
        "KAFKA_OS_COVERAGE_MISSING",
        "TRIVY_VERSION_MISMATCH",
    }
)
EVIDENCE = frozenset(
    {
        "OCI_RECEIPT",
        "SCAN_INVENTORY_MISMATCH",
        "SCAN_IMAGE_ID",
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
        "IMAGE_ID_CHANGED",
        "IMAGE_SCAN_SEVERITY_UNEXPECTED",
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
        UnicodeDecodeError,
        OSError,
        FileNotFoundError,
        PermissionError,
        TimeoutError,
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
