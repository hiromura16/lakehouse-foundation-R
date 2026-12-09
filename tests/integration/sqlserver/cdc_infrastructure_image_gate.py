"""Isolated CDC image receipt and security coverage gate."""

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

from tests.integration.sqlserver import (
    cdc_fedora_reviewed_lock as reviewed_lock,
)
from tests.integration.sqlserver import cdc_gate_diagnostics as diagnostic
from tests.integration.sqlserver import cdc_infrastructure_fedora as fedora

ROOT = Path(__file__).resolve().parents[3]
IMAGES = ROOT / "scripts/cdc_infrastructure_images.py"
SCANNER = ROOT / "tools/quality/image-security-scan.py"
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
SLOTS = ("kafka", "connect")
SEVERITIES = ("CRITICAL", "HIGH")
FIX_STATES = ("fix_available", "no_fix_listed")
DOCKER = ("docker", "--context", "default")
FEDORA_REPOSITORY = "updates-released-f44"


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


def check_fedora(report, image_id, now):
    """Allow only current Fedora 44 stable proof for the scanned Connect ID."""
    require(
        report["image_id"] == image_id
        and type(report["fedora_version"]) is int
        and report["fedora_version"] == 44
        and report["fedora_repository"] == FEDORA_REPOSITORY,
        "FEDORA_SCOPE_MISMATCH",
    )
    fresh(report["metadata_updated_utc"], now, timedelta(days=7))
    require(
        all(
            digest("sha256:" + report[key])
            for key in ("repomd_sha256", "updateinfo_sha256")
        )
        and type(report["installed_fedora_rpms"]) is int
        and report["installed_fedora_rpms"] > 0
        and type(report["excluded_non_fedora_package_rows"]) is int
        and report["excluded_non_fedora_package_rows"] >= 0,
        "FEDORA_INVENTORY_MISSING",
    )
    counts = report["counts"]
    require(set(counts) == {"Critical", "Important"}, "FEDORA_COUNTS_MISSING")
    for reason in counts.values():
        for key in (
            "name_arch_pairs_with_vendor_update",
            "vendor_advisories_with_update",
            "unique_cves_with_vendor_update",
        ):
            require(
                type(reason[key]) is int and reason[key] == 0,
                "FEDORA_APPLICABLE_UPDATE_OR_BAD_COUNT",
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


def scan_evidence(slot, image_id, record, raw, scan_report):
    """Bind inventory and counts to the exact scan input and image role."""
    require(slot in SLOTS and digest(image_id), "SCAN_SLOT_OR_IMAGE_ID")
    require(
        record.get("image_id") == image_id and "error" not in record,
        "TRIVY_RECORD_ID",
    )
    with diagnostic.scope("trivy-result-schema", slot):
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
            require(
                slot == "kafka" and kind == ("os-pkgs", "alpine"),
                "TRIVY_UNEXPECTED_RESULT",
            )
    require(jar > 0, "TRIVY_JAR_INVENTORY_MISSING")
    if slot == "kafka":
        require(
            distro == "alpine" and observed["os_scanned"] is True,
            "KAFKA_OS_COVERAGE_MISSING",
        )
        with diagnostic.scope("coverage-aggregation", slot):
            require_counts(observed["counts"], {"alpine", "jar"})
        coverage = "trivy_evaluated"
    else:
        require(
            distro == "fedora"
            and os_name == "44"
            and observed["os_scanned"] is False,
            "CONNECT_UNEXPECTED_OS_COVERAGE",
        )
        with diagnostic.scope("coverage-aggregation", slot):
            require_counts(observed["counts"], {"jar"})
        coverage = "trivy_not_evaluated_fedora44"
    return {
        "image_id": image_id,
        "os_coverage": coverage,
        "jar_packages": jar,
        "counts": observed["counts"],
    }


def evaluate(ids, databases, records, raw, scan_report, vendor, now):
    """Join two scan records and the same-image limited vendor proof."""
    with diagnostic.scope("coverage-aggregation", "pair"):
        require(
            tuple(ids) == SLOTS
            and len(set(ids.values())) == 2
            and len(records) == len(raw) == 2,
            "SCAN_INVENTORY_MISMATCH",
        )
    with diagnostic.scope("trivy-db-condition", "pair"):
        check_databases(databases, now)
    result = {}
    for (slot, ident), record, payload in zip(
        ids.items(), records, raw, strict=True
    ):
        with diagnostic.scope("trivy-result-schema", slot):
            result[slot] = scan_evidence(
                slot, ident, record, payload, scan_report
            )
    with diagnostic.scope("advisory-evaluation", "connect"):
        vendor_result = vendor(ids["connect"])
        check_fedora(vendor_result, ids["connect"], now)
    return result, vendor_result


def run(argv, data=None):
    """Bound commands, and never expose raw stderr or credential context."""
    return subprocess.check_output(
        argv, cwd=ROOT, input=data, stderr=subprocess.DEVNULL, timeout=180
    )


def resolve_archive(archives, slot):
    """Reverify archived bytes and engine Linux/amd64 manifest by ID."""
    row = json.loads((archives / f"{slot}.json").read_bytes())
    sha, manifest, config = (
        row[k] for k in ("archive_sha256", "manifest", "config")
    )
    require(all(digest(k) for k in (sha, manifest, config)), "OCI_RECEIPT")
    run(
        [
            sys.executable,
            IMAGES,
            "archive",
            archives / f"{slot}.tar",
            "--sha256",
            sha.removeprefix("sha256:"),
            "--manifest",
            manifest,
            "--config",
            config,
        ]
    )
    alias = run([sys.executable, IMAGES, "local-tag", slot, "archive"])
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
    print(f"CDC_IMAGE_{slot.upper()}={manifest} {config}", flush=True)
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
        provenance = reviewed_lock.verify()
        stage = "verified-oci"
        ids = {}
        for slot in SLOTS:
            with diagnostic.scope("verified-oci", slot):
                ids[slot] = resolve_archive(archives, slot)
        with tempfile.TemporaryDirectory(
            dir=runner, prefix="cdc-image-security-"
        ) as directory:
            output = Path(directory)
            with diagnostic.scope("trivy-db-condition", "pair"):
                scanner = runpy.run_path(str(SCANNER))
                databases, records = scanner["examine"](
                    list(ids.values()),
                    scanner["tool_runner"](str(tool), output),
                    output,
                )
            raw = []
            for index, slot in enumerate(SLOTS, start=1):
                with diagnostic.scope("trivy-result-schema", slot):
                    path = output / f"image-{index:02d}.json"
                    require(path.is_file(), "TRIVY_RAW_RESULT_MISSING")
                    payload = json.loads(path.read_bytes())
                    require(type(payload) is dict, "TRIVY_RAW_RESULT_SCHEMA")
                    raw.append(payload)

            def vendor(ident):
                report = fedora.examine(run, ident)
                report.pop("applicable_updates")
                return report

            scans, report = evaluate(
                ids,
                databases,
                records,
                raw,
                scanner["scan_report"],
                vendor,
                datetime.now(UTC),
            )
        if args.poc_runtime_receipt:
            stage = "poc-derived-receipt"
            # Only reached after exact image/coverage/advisory evaluation.
            path = archives / "poc-derived-security.json"
            with path.open("x", encoding="utf-8") as fd:
                os.fchmod(fd.fileno(), 0o600)
                json.dump({"checkout": sha, "manifests": ids}, fd)
        print(
            json.dumps(
                {
                    "scans": scans,
                    "reviewed_fedora_rpm_lock": provenance,
                    "fedora_supplement_not_full_os_coverage": report,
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
