"""Inspect or build the exact Foundation R 27-slot public image inventory."""

import argparse
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

HEAD = "210ca3480a3e138dc34598282c0a9221c08b2851"
PUBLIC = {
    "storage": "chrislusf/seaweedfs:4.55@sha256:"
    "7ca46aeae2f223b37e5d91593c17ab37738eec6df6ab69b48a0487f7643342b9",
    "influx-explorer": "docker.io/influxdata/influxdb3-ui:1.12.0@sha256:"
    "01a29e2e547574dbd112412af0ea81992f05457b0ce887d30453606b864d20e4",
    "catalog-db": "postgres:18.7-alpine3.24@sha256:"
    "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71",
    "observe-forwarder": "prom/prometheus:v3.16.0@sha256:"
    "89c1a644817e9ad70fa2af76c84898e327c1de7063735f962e8313b1e28672c3",
    "catalog": "quay.io/lakekeeper/catalog:v0.15.1@sha256:"
    "22dcb6044c106a962c242b70051bd226bd50c9134c763121d8713c37fe9a70ec",
}
STANDARD = (
    "blackbox",
    "data-browser",
    "grafana",
    "health-relay",
    "influxdb3",
    "lakehouse",
    "n8n",
    "openobserve",
    "ops-proxy",
    "prometheus",
    "read-api",
    "tools-portal",
)
INFLUX = (
    "blackbox",
    "grafana",
    "health-relay",
    "influxdb-local",
    "lakehouse",
    "prometheus",
    "read-api",
)
BUILD_ARRAYS = {
    "standard": STANDARD,
    "alerting": ("alertmanager",),
    "influx": INFLUX,
}
CVE = re.compile(r"CVE-\d{4}-\d{4,}")


def compose_models(run, scratch, env):
    """Use only synthetic temporary fixture files and two distinct projects."""
    site, tools, token = (
        scratch / "site.env",
        scratch / "tools",
        scratch / "token",
    )
    run(
        "python3",
        "native/setup.py",
        "--output",
        str(site),
        "--landing",
        str(scratch / "landing"),
    )
    run("python3", "native/tools/setup.py", "--directory", str(tools))
    token.write_text("test-only\n")
    with site.open("a") as stream:
        stream.write(f"LAKEHOUSE_OPS_HTPASSWD={tools}/operator.htpasswd\n")
    env.update(
        LOCAL_INFLUX_INSTANCE="fixture", LOCAL_INFLUX_TOKEN_FILE=str(token)
    )
    base = (
        "docker",
        "--context",
        "default",
        "compose",
        "--env-file",
        str(site),
    )
    core = (*base, "--project-name", "exact-scan-main", "-f", "compose.yaml")
    models = {
        "standard": (
            *core,
            "--env-file",
            str(tools / "tools.env"),
            "-f",
            "compose.gui.yaml",
            "-f",
            "compose.tools.yaml",
            "--profile",
            "tools-metrics",
        ),
        "alerting": (*core, "-f", "compose.alerting.yaml"),
        "influx": (
            *base,
            "--project-name",
            "exact-scan-influx",
            "-f",
            "compose.yaml",
            "-f",
            "compose.influx.local.yaml",
        ),
    }
    services = {
        label: json.loads(run(*prefix, "config", "--format", "json"))[
            "services"
        ]
        for label, prefix in models.items()
    }
    for name, reference in PUBLIC.items():
        service = services["standard"][name]
        if service.get("image") != reference or "build" in service:
            raise ValueError("PUBLIC_COMPOSE_PIN_CHANGED")
    if (
        services["standard"]["catalog-migrate"].get("image")
        != PUBLIC["catalog"]
    ):
        raise ValueError("CATALOG_MIGRATION_PIN_CHANGED")
    if (
        services["standard"]["prometheus"]["build"]["args"].get("TOOL_TARGETS")
        != "1"
    ):
        raise ValueError("STANDARD_TOOLS_PROMETHEUS_TARGET_CHANGED")
    return models, services


def slot_plan(services, run):
    """Keep original scan positions without substituting equal image IDs."""
    slots = [(f"public/{service}", ref) for service, ref in PUBLIC.items()]
    for kind in ("kafka", "connect"):
        reference = run(
            "python3",
            "scripts/cdc_infrastructure_images.py",
            "local-tag",
            kind,
            "archive",
        ).strip()
        slots.append((f"cdc/{kind}", reference))
    for label in ("alerting", "standard", "influx"):
        for service in BUILD_ARRAYS[label]:
            entry = services[label][service]
            if not isinstance(entry.get("build"), dict):
                raise TypeError("LOCAL_COMPOSE_BUILD_MISSING")
            project = (
                "exact-scan-influx" if label == "influx" else "exact-scan-main"
            )
            ref = entry.get("image", f"{project}-{service}")
            if ref != f"{project}-{service}":
                raise ValueError("LOCAL_COMPOSE_REFERENCE_CHANGED")
            slots.append((f"{label}/{service}", ref))
    if len(slots) != 27 or len({ref for _, ref in slots}) != 27:
        raise ValueError("EXPECTED_27_DISTINCT_REFS")
    return slots


def report(records, slots, output):
    """Separate slot, immutable-ID, and distinct CVE totals."""
    by_slot, by_id, advisories, cves = Counter(), Counter(), {}, {}
    locations, uncovered = set(), []
    for (label, _), record in zip(slots, records, strict=True):
        if not record.get("os_scanned"):
            uncovered.append(label)
        if "file" not in record:
            continue
        image_id = record["image_id"]
        for entry in json.loads((output / record["file"]).read_text())[
            "Results"
        ]:
            package_type = entry["Type"]
            for item in entry.get("Vulnerabilities") or ():
                fix = bool(item.get("FixedVersion"))
                key = (
                    item["Severity"],
                    "fix-listed" if fix else "no-fix-listed",
                )
                by_slot[key] += 1
                unique = item["VulnerabilityID"]
                advisories.setdefault(key, set()).add(unique)
                if CVE.fullmatch(unique):
                    cves.setdefault(key, set()).add(unique)
                location = (
                    image_id,
                    package_type,
                    entry["Target"],
                    item.get("PkgPath"),
                    unique,
                    item["PkgName"],
                    item["InstalledVersion"],
                )
                if location not in locations:
                    locations.add(location)
                    by_id[key] += 1
    counts = [
        {
            "severity": severity,
            "fix": fix,
            "detections_across_27_slots": count,
            "detections_dedup_by_image_and_location": by_id[(severity, fix)],
            "unique_vulnerability_ids": len(advisories[(severity, fix)]),
            "unique_cve_ids": len(cves.get((severity, fix), ())),
        }
        for (severity, fix), count in sorted(by_slot.items())
    ]
    all_cves = set().union(*cves.values()) if cves else set()
    return counts, uncovered, len(all_cves)


def check_disk(path):
    """Require working space between groups; do not delete runner images."""
    if shutil.disk_usage(path).free < 2 * 1024**3:
        raise OSError("RUNNER_DISK_LOW")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--trivy", default="trivy")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    source = args.source.absolute()
    if not args.prepare_only and (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("RUNNER_OS") != "Linux"
        or os.environ.get("RUNNER_ARCH") != "X64"
        or os.environ.get("GITHUB_EVENT_NAME") != "pull_request"
        or os.environ.get("GITHUB_BASE_REF") != "main"
        or os.environ.get("GITHUB_REPOSITORY", "").lower()
        != "hiromura16/lakehouse-foundation-r"
        or os.uname().machine != "x86_64"
        or not args.output
    ):
        parser.error("EXACT_SCAN_HOSTED_AMD64_ONLY_AND_OUTPUT_REQUIRED")
    os.umask(0o077)
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "COMPOSE_DISABLE_ENV_FILE": "1",
    }
    for key in (
        "GITHUB_ACTIONS",
        "GITHUB_REPOSITORY",
        "RUNNER_ENVIRONMENT",
        "RUNNER_OS",
    ):
        if key in os.environ:
            env[key] = os.environ[key]

    def run(*argv):
        return subprocess.check_output(
            argv,
            cwd=source,
            env=env,
            text=True,
            timeout=1800,
            stderr=subprocess.DEVNULL,
        )

    stage_name = "initialization"

    def stage(label):
        nonlocal stage_name
        stage_name = label
        if not args.prepare_only:
            print(f"EXACT_SCAN_STAGE={label}", flush=True)

    try:
        return execute_stages(args, env, run, stage)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        print(
            f"EXACT_SCAN_FAILED_STAGE={stage_name} "
            f"TYPE={type(error).__name__}",
            file=sys.stderr,
        )
        return 2


def execute_stages(args, env, run, stage):
    """Stage names are fixed here; errors do not interpolate argv or paths."""
    tmp_parent = (
        Path(os.environ["RUNNER_TEMP"]) if not args.prepare_only else None
    )
    stage("verify-source")
    with tempfile.TemporaryDirectory(
        prefix="foundation-exact-27-", dir=tmp_parent
    ) as directory:
        scratch = Path(directory)
        env.update(HOME=str(scratch), TMPDIR=str(scratch))
        if not args.prepare_only:
            env.update(
                DOCKER_HOST="unix:///var/run/docker.sock",
                DOCKER_CONFIG=str(scratch / "docker"),
                GITHUB_ENV=str(scratch / "github.env"),
                RUNNER_TEMP=str(scratch),
            )
            Path(env["DOCKER_CONFIG"]).mkdir()
        if run("git", "rev-parse", "HEAD").strip() != HEAD:
            raise ValueError("REVIEWED_DRAFT_COMMIT_REQUIRED")
        if run(
            "git", "status", "--porcelain", "--untracked-files=all"
        ).strip():
            raise ValueError("CLEAN_EXACT_SOURCE_REQUIRED")
        if not args.prepare_only:
            stage("prepare-compose")
        models, services = compose_models(run, scratch, env)
        slots = slot_plan(services, run)
        if args.prepare_only:
            print(json.dumps(slots, indent=2))
            return 0
        stage("verify-docker-platform")
        if (
            run(
                "docker",
                "--context",
                "default",
                "version",
                "--format",
                "{{.Server.Os}}/{{.Server.Arch}}",
            ).strip()
            != "linux/amd64"
        ):
            raise ValueError("DOCKER_PLATFORM_MISMATCH")
        stage("pull-public-pins")
        check_disk(scratch)
        for ref in PUBLIC.values():
            run(
                "docker",
                "--context",
                "default",
                "pull",
                "--platform",
                "linux/amd64",
                ref,
            )
        stage("build-cdc-oci")
        check_disk(scratch)
        run("bash", "tests/integration/sqlserver/cdc_infrastructure_images.sh")
        for label, names in BUILD_ARRAYS.items():
            stage(f"build-{label}")
            check_disk(scratch)
            run(*models[label], "build", "--pull", *names)
        stage("pin-local-image-identities")
        ids = []
        for _, ref in slots:
            resolved = run(
                "docker",
                "--context",
                "default",
                "image",
                "inspect",
                "--format",
                "{{.Id}} {{.Os}}/{{.Architecture}}",
                ref,
            ).strip()
            image_id, platform = resolved.split()
            if platform != "linux/amd64" or not re.fullmatch(
                r"sha256:[a-f0-9]{64}", image_id
            ):
                raise ValueError("IMMUTABLE_LINUX_AMD64_IMAGE_REQUIRED")
            ids.append(image_id)
        stage("scan-27-immutable-image-slots")
        check_disk(scratch)
        output = args.output.resolve()
        output.mkdir(mode=0o700)
        binary = shutil.which(args.trivy)
        if not binary:
            raise ValueError("CHECKSUM_VERIFIED_TRIVY_0_76_2_REQUIRED")
        # examine() calls Trivy once per original inventory slot.
        scanner = runpy.run_path(
            str(args.source.resolve() / "scripts/image-security-scan.py")
        )
        os.environ.clear()
        os.environ.update(env)
        metadata, records = scanner["examine"](
            ids,
            scanner["tool_runner"](str(Path(binary).resolve()), output),
            output,
        )
        counts, uncovered, unique_cves = report(records, slots, output)
        summary = {
            "source": HEAD,
            "trivy": metadata,
            "slots": len(slots),
            "unique_image_ids": len(set(ids)),
            "id_by_slot": dict(
                zip((slot for slot, _ in slots), ids, strict=True)
            ),
            "successful_scans": sum("file" in record for record in records),
            "unique_cves_all_buckets": unique_cves,
            "per_slot": {
                label: {
                    key: row[key]
                    for key in ("os", "os_scanned", "counts", "error")
                    if key in row
                }
                for (label, _), row in zip(slots, records, strict=True)
            },
            "os_uncovered_or_failed": uncovered,
            "counts": counts,
        }
        (output / "summary.json").write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary, indent=2))
        return int(
            bool(
                uncovered
                or any(
                    row["severity"] == "CRITICAL"
                    and row["fix"] == "fix-listed"
                    for row in counts
                )
            )
        )


if __name__ == "__main__":
    raise SystemExit(main())
