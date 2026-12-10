"""Verify isolated Kafka OCI receipt and Trivy security coverage."""

import argparse
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tests.integration.sqlserver import cdc_gate_diagnostics as diagnostic

ROOT = Path(__file__).resolve().parents[3]
IMAGES = ROOT / "scripts/cdc_infrastructure_images.py"
SCANNER = ROOT / "tools/quality/image-security-scan.py"
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
SEVERITIES = ("CRITICAL", "HIGH")
FIX_STATES = ("fix_available", "no_fix_listed")
DOCKER = ("docker", "--context", "default")


def require(condition, reason):
    """Reject ambiguous evidence without printing external content."""
    if not condition:
        raise ValueError(reason)


def digest(value):
    """Only immutable full SHA-256 identifiers qualify."""
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def fresh(when, now, age):
    """Reject missing, expired, naive or unexpectedly future metadata."""
    moment = datetime.fromisoformat(when)
    require(
        moment.utcoffset() is not None
        and now - age <= moment <= now + timedelta(minutes=10),
        "SECURITY_METADATA_STALE",
    )
    return moment


def check_databases(databases, now):
    """Require both current official databases from the existing scanner."""
    for name, version, hours in (
        ("VulnerabilityDB", 2, 48),
        ("JavaDB", 1, 96),
    ):
        row = databases[name]
        require(type(row["Version"]) is int, "TRIVY_DATABASE_SCHEMA")
        require(row["Version"] == version, "TRIVY_DATABASE_SCHEMA")
        updated = fresh(row["UpdatedAt"], now, timedelta(hours=hours))
        next_update = datetime.fromisoformat(row["NextUpdate"])
        require(
            next_update.utcoffset() is not None
            and updated < next_update
            and now <= next_update,
            "TRIVY_DATABASE_EXPIRED",
        )


def require_counts(counts, expected_types):
    """Report detected HIGH; never permit any detected CRITICAL."""
    require(set(counts) == expected_types, "TRIVY_RESULT_CLASS")
    for severity_counts in counts.values():
        require(set(severity_counts) == set(SEVERITIES), "TRIVY_COUNT_SHAPE")
        for severity, values in severity_counts.items():
            require(set(values) == set(FIX_STATES), "TRIVY_COUNT_SHAPE")
            for n in values.values():
                require(type(n) is int and n >= 0, "TRIVY_COUNT_SHAPE")
                require(severity != "CRITICAL" or n == 0, "TRIVY_CRITICAL")


def scan_evidence(image_id, record, raw, scan_report):
    """Bind inventory and counts to the exact Kafka scan input."""
    require(digest(image_id), "SCAN_IMAGE_ID")
    require(
        record.get("image_id") == image_id and "error" not in record,
        "TRIVY_RECORD_ID",
    )
    with diagnostic.scope("trivy-result-schema", "kafka"):
        observed = scan_report(raw, image_id)
    require(
        all(record.get(key) == value for key, value in observed.items()),
        "TRIVY_RECORD_DRIFT",
    )
    image_config = raw["Metadata"]["ImageConfig"]
    require(
        (image_config["os"], image_config["architecture"])
        == ("linux", "amd64"),
        "TRIVY_PLATFORM",
    )
    results = raw["Results"]
    os_name = raw["Metadata"]["OS"]["Name"]
    require(isinstance(os_name, str) and bool(os_name), "TRIVY_OS_VERSION")
    distro = observed["os"]
    jar = 0
    for row in results:
        kind = (row["Class"], row["Type"])
        pkgs = row.get("Packages")
        require(
            type(pkgs) is list
            and bool(pkgs)
            and all(
                isinstance(p, dict)
                and isinstance(p.get("Name"), str)
                and bool(p["Name"])
                for p in pkgs
            ),
            "TRIVY_INVENTORY_MISSING",
        )
        vulnerabilities = row.get("Vulnerabilities")
        require(
            vulnerabilities is None
            or (
                type(vulnerabilities) is list
                and all(
                    isinstance(v, dict)
                    and v.get("Severity") in SEVERITIES
                    and (
                        v.get("FixedVersion") is None
                        or isinstance(v["FixedVersion"], str)
                    )
                    for v in vulnerabilities
                )
            ),
            "TRIVY_INVALID_VULNERABILITIES",
        )
        if kind == ("lang-pkgs", "jar"):
            jar += len(pkgs)
        else:
            require(kind == ("os-pkgs", "alpine"), "TRIVY_UNEXPECTED_RESULT")
    require(jar > 0, "TRIVY_JAR_INVENTORY_MISSING")
    require(
        distro == "alpine" and observed["os_scanned"] is True,
        "KAFKA_OS_COVERAGE_MISSING",
    )
    with diagnostic.scope("coverage-aggregation", "kafka"):
        require_counts(observed["counts"], {"alpine", "jar"})
    return {
        "image_id": image_id,
        "os_coverage": "trivy_evaluated",
        "jar_packages": jar,
        "counts": observed["counts"],
    }


def evaluate(image_id, databases, records, raw, scan_report, now):
    """Require matching Kafka coverage, Alpine/JAR counts and fresh DBs."""
    with diagnostic.scope("coverage-aggregation", "kafka"):
        require(len(records) == 1, "SCAN_INVENTORY_MISMATCH")
    with diagnostic.scope("trivy-db-condition", "kafka"):
        check_databases(databases, now)
    with diagnostic.scope("trivy-result-schema", "kafka"):
        return scan_evidence(image_id, records[0], raw, scan_report)


def run(argv, data=None):
    """Bound commands, and never expose raw stderr or credential context."""
    return subprocess.check_output(
        argv, cwd=ROOT, input=data, stderr=subprocess.DEVNULL, timeout=180
    )


def resolve_archive(archives):
    """Reverify archived bytes and engine Linux/amd64 manifest by ID."""
    row = json.loads((archives / "kafka.json").read_bytes())
    sha, manifest, config = (
        row[k] for k in ("archive_sha256", "manifest", "config")
    )
    require(all(digest(k) for k in (sha, manifest, config)), "OCI_RECEIPT")
    run(
        [
            sys.executable,
            IMAGES,
            "archive",
            archives / "kafka.tar",
            "--sha256",
            sha.removeprefix("sha256:"),
            "--manifest",
            manifest,
            "--config",
            config,
        ]
    )
    alias = run([sys.executable, IMAGES, "local-tag", "kafka", "archive"])
    alias = alias.decode().strip()
    for reference in (alias, manifest):
        run(
            [
                sys.executable,
                IMAGES,
                "inspect-local",
                reference,
                "--manifest",
                manifest,
            ]
        )
    inspect = run(
        [
            *DOCKER,
            "image",
            "inspect",
            "--format",
            "{{.Id}} {{.Os}}/{{.Architecture}}",
            alias,
        ]
    )
    require(
        inspect.decode().strip() == manifest + " linux/amd64",
        "ENGINE_TARGET_NOT_AMD64_MANIFEST",
    )
    print(f"CDC_IMAGE_KAFKA={manifest} {config}", flush=True)
    return manifest


def main():
    """Run only using the exact isolated workflow build outputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--poc-runtime-receipt", action="store_true")
    args = parser.parse_args()
    stage = "runner"
    try:
        require(
            os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("RUNNER_OS") == "Linux"
            and os.environ.get("RUNNER_ARCH") == "X64"
            and os.uname().machine == "x86_64"
            and os.environ.get("GITHUB_REPOSITORY", "").lower()
            == "hiromura16/lakehouse-foundation-r",
            "HOSTED_ONLY",
        )
        runner = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        archives = Path(os.environ["CDC_INFRA_ARCHIVES_DIR"]).resolve(
            strict=True
        )
        tool = Path(os.environ["CDC_TRIVY"]).resolve(strict=True)
        require(
            archives.parent == runner
            and archives.name.startswith("cdc-infrastructure-oci.")
            and tool.parent.parent == runner
            and tool.parent.name.startswith("cdc-trivy."),
            "RUNNER_OWNERSHIP",
        )
        sha = os.environ["GITHUB_SHA"]
        require(
            re.fullmatch(r"[a-f0-9]{40}", sha)
            and run(["git", "rev-parse", "HEAD"]).decode().strip() == sha
            and not run(
                ["git", "status", "--porcelain", "--untracked-files=all"]
            ),
            "CHECKOUT_DRIFT",
        )
        with diagnostic.scope("verified-oci", "kafka"):
            image_id = resolve_archive(archives)
        with tempfile.TemporaryDirectory(
            dir=runner, prefix="cdc-image-security-"
        ) as directory:
            output = Path(directory)
            with diagnostic.scope("trivy-db-condition", "kafka"):
                scanner = runpy.run_path(str(SCANNER))
                databases, records = scanner["examine"](
                    [image_id],
                    scanner["tool_runner"](str(tool), output),
                    output,
                )
            with diagnostic.scope("trivy-result-schema", "kafka"):
                path = output / "image-01.json"
                require(path.is_file(), "TRIVY_RAW_RESULT_MISSING")
                payload = json.loads(path.read_bytes())
                require(type(payload) is dict, "TRIVY_RAW_RESULT_SCHEMA")

            scan = evaluate(
                image_id,
                databases,
                records,
                payload,
                scanner["scan_report"],
                datetime.now(UTC),
            )
        if args.poc_runtime_receipt:
            stage = "poc-derived-receipt"
            # Only reached after exact Kafka image and coverage verification.
            path = archives / "poc-derived-security.json"
            with path.open("x", encoding="utf-8") as fd:
                os.fchmod(fd.fileno(), 0o600)
                json.dump(
                    {"checkout": sha, "manifests": {"kafka": image_id}}, fd
                )
        print(
            json.dumps(
                {
                    "scans": {"kafka": scan},
                    "trivy_database_utc": {
                        k: databases[k]["UpdatedAt"]
                        for k in ("VulnerabilityDB", "JavaDB")
                    },
                },
                sort_keys=True,
            )
        )
        return 0
    except Exception as error:
        print(diagnostic.failure(error, stage), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
