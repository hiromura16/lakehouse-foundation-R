"""Scope Hosted #90 security evidence to its actual synthetic OCI runtime."""

import argparse
import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from scripts import cdc_infrastructure_images as images
from tests.integration.sqlserver import cdc_infrastructure_image_gate as gate

DOCKER = ("docker", "--context", "default")
MAX_JSON = 4 * 1024**2
SCOPE = {
    "catalog-db": "postgres",
    "catalog-migrate": "catalog",
    "catalog": "catalog",
    "storage": "storage",
    "generic-sqlserver": "sqlserver",
    "trino-generic-cdc": "trino",
    "cdc-control-pgadmin": "pgadmin",
    "lakehouse": "native",
    "native-cdc": "native",
    "trino-readback": "native",
    "generic-pgadmin-probe": "native",
    "generic-broker": "kafka",
    "generic-connect": "connect",
}
DIAGNOSTIC_SERVICES = {"cdc-control-pgadmin", "generic-pgadmin-probe"}
EXTERNAL = {
    "postgres": (
        "docker.io/library/postgres:18.7-alpine3.24@sha256:"
        "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71"
    ),
    "catalog": (
        "quay.io/lakekeeper/catalog:v0.15.1@sha256:"
        "22dcb6044c106a962c242b70051bd226bd50c9134c763121d8713c37fe9a70ec"
    ),
    "storage": (
        "docker.io/chrislusf/seaweedfs:4.55@sha256:"
        "7ca46aeae2f223b37e5d91593c17ab37738eec6df6ab69b48a0487f7643342b9"
    ),
    "sqlserver": (
        "mcr.microsoft.com/mssql/server@sha256:"
        "11927f5edc5122658e90b3a80ee36e8aef779310bf771415c1d89271859c73fd"
    ),
    "trino": (
        "docker.io/trinodb/trino:484@sha256:"
        "0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1"
    ),
    "pgadmin": (
        "docker.io/dpage/pgadmin4:9.19@sha256:"
        "3591b3d02910dcd817dec6fcaa681c278ba6966945283dd0ea0042731c330c83"
    ),
}
NATIVE_TAG = "foundation-r-generic-cdc-native:isolated-verified"
NATIVE_PYTHON = (
    "docker.io/library/python:3.14-slim@sha256:"
    "f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604"
)
NATIVE_BUILD_UV = (
    "ghcr.io/astral-sh/uv:0.13.7@sha256:"
    "96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490"
)
PROJECT = re.compile(r"generic-cdc-e2e-[0-9]{1,24}-[0-9]{1,8}")


def required(condition, reason):
    """Keep policy failures on a fixed, redacted vocabulary."""
    if not condition:
        raise ValueError(reason)


def run(*argv, timeout=90):
    """Only request explicitly selected metadata; do not output raw errors."""
    return subprocess.check_output(
        argv, cwd=gate.ROOT, stderr=subprocess.DEVNULL, timeout=timeout
    )


def hidden(*argv, timeout=90):
    """Discard raw build output, which can include addresses."""
    subprocess.run(
        argv,
        cwd=gate.ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=timeout,
    )


def hosted():
    """Enforce the same remote-only boundaries as the existing image gate."""
    required(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "Linux"
        and os.environ.get("RUNNER_ARCH") == "X64"
        and os.uname().machine == "x86_64"
        and os.environ.get("GITHUB_REPOSITORY", "").lower()
        == "hiromura16/lakehouse-foundation-r"
        and not any(
            k in os.environ for k in ("DOCKER_HOST", "DOCKER_CONTEXT")
        ),
        "POC_RUNTIME_HOSTED_ONLY",
    )
    runner = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    archive = Path(os.environ["CDC_INFRA_ARCHIVES_DIR"]).resolve(strict=True)
    required(
        archive.parent == runner
        and archive.name.startswith("cdc-infrastructure-oci.")
        and archive.stat().st_uid == os.getuid()
        and archive.stat().st_mode & 0o077 == 0,
        "POC_RUNTIME_ARCHIVE_ROOT",
    )
    sha = os.environ["GITHUB_SHA"]
    required(
        re.fullmatch(r"[a-f0-9]{40}", sha)
        and run("git", "rev-parse", "HEAD").decode().strip() == sha
        and not run("git", "status", "--porcelain", "--untracked-files=all"),
        "POC_RUNTIME_CHECKOUT_DRIFT",
    )
    return runner, archive, sha


def canonical(reference):
    """Normalize Docker Hub aliases, never infer or accept another origin."""
    repo, sep, digest = reference.rpartition("@")
    required(sep == "@" and gate.digest(digest), "POC_RUNTIME_REF_DIGEST")
    if ":" in repo.rsplit("/", 1)[-1]:
        repo = repo.rsplit(":", 1)[0]
    first, _, rest = repo.partition("/")
    if first in {"docker.io", "registry-1.docker.io", "index.docker.io"}:
        repo = rest
    elif "." in first or ":" in first:
        return f"{repo}@{digest}"
    if "/" not in repo:
        repo = "library/" + repo
    return f"docker.io/{repo}@{digest}"


def engine_image(reference):
    """Require one actual Linux/amd64 manifest-ID from containerd."""
    fmt = "\n".join(
        "{{json ." + field + "}}"
        for field in ("Descriptor", "Id", "Os", "Architecture", "RepoDigests")
    )
    rows = run(
        *DOCKER,
        "image",
        "inspect",
        "--platform",
        "linux/amd64",
        "--format",
        fmt,
        reference,
    ).splitlines()
    required(len(rows) == 5, "POC_RUNTIME_ENGINE_DESCRIPTOR")
    descriptor, ident, os_name, arch, refs = map(json.loads, rows)
    required(
        gate.digest(ident)
        and isinstance(descriptor, dict)
        and descriptor.get("digest") == ident
        and descriptor.get("mediaType")
        in {images.OCI_MANIFEST, images.DOCKER_MANIFEST}
        and (os_name, arch) == ("linux", "amd64"),
        "POC_RUNTIME_ENGINE_DESCRIPTOR",
    )
    if "@" in reference:
        required(
            isinstance(refs, list)
            and canonical(reference) in {canonical(ref) for ref in refs},
            "POC_RUNTIME_ORIGIN_DIGEST",
        )
    return ident


def check_native_inputs(dockerfile):
    """Pin all external native build inputs, separate from runtime images."""
    instructions = dockerfile.splitlines()
    base = [
        line.split()
        for line in instructions
        if re.match(r"^\s*FROM\s", line, re.IGNORECASE)
    ]
    required(
        base
        == [
            ["FROM", NATIVE_PYTHON, "AS", "base"],
            ["FROM", NATIVE_PYTHON, "AS", "service"],
            ["FROM", "service", "AS", "poc"],
            ["FROM", "service", "AS", "runtime"],
        ],
        "POC_RUNTIME_NATIVE_INPUTS",
    )
    copied = [
        match
        for line in instructions
        for match in re.findall(r"(?i)(?<!\S)--from(?:=|\s+)([^\s]+)", line)
        if not re.match(r"^\s*#", line)
    ]
    required(
        copied == [NATIVE_BUILD_UV, "base", "base"],
        "POC_RUNTIME_NATIVE_INPUTS",
    )


def native(runner):
    """Build and verify one native OCI with only checked-in public inputs."""
    check_native_inputs((gate.ROOT / "native/Dockerfile").read_text())
    with tempfile.TemporaryDirectory(
        dir=runner, prefix="cdc-poc-native-"
    ) as d:
        directory = Path(d)
        archive = directory / "native.tar"
        builder = directory.name
        builder_source = (
            run(sys.executable, str(gate.IMAGES), "builder-ref")
            .decode()
            .strip()
        )
        hidden(
            *DOCKER,
            "buildx",
            "create",
            "--name",
            builder,
            "--driver",
            "docker-container",
            "--driver-opt",
            f"image={builder_source}",
        )
        try:
            hidden(
                *DOCKER,
                "buildx",
                "build",
                "--builder",
                builder,
                "--platform",
                "linux/amd64",
                "--target",
                "runtime",
                "--no-cache",
                "--pull",
                "--provenance=false",
                "--sbom=false",
                "--file",
                "native/Dockerfile",
                "--output",
                f"type=oci,compression=gzip,name={NATIVE_TAG},dest={archive}",
                ".",
                timeout=720,
            )
            with archive.open("rb") as fd:
                checksum, _size = images.hash_stream(fd)
            _, manifest, _ = images.verify_archive(
                archive, checksum.removeprefix("sha256:")
            )
            hidden(*DOCKER, "image", "load", "--input", str(archive))
            required(
                engine_image(NATIVE_TAG) == manifest,
                "POC_RUNTIME_NATIVE_DRIFT",
            )
            return manifest
        finally:
            hidden(*DOCKER, "buildx", "rm", builder)


def require_report(record, ident):
    """Require proven OS inventory and zero fixable or unfixed CRITICAL."""
    required(
        record.get("image_id") == ident
        and "error" not in record
        and record.get("os_scanned") is True
        and bool(record.get("counts")),
        "POC_RUNTIME_SCAN_COVERAGE",
    )
    gate.require_counts(record["counts"], set(record["counts"]))


def derived(archive, slot):
    """Recheck the same exact broker/Connect OCI accepted by the prior gate."""
    archive_row = json.loads((archive / f"{slot}.json").read_bytes())
    manifest, config = archive_row["manifest"], archive_row["config"]
    required(
        gate.digest(manifest) and gate.digest(config),
        "POC_RUNTIME_DERIVED_RECEIPT",
    )
    tag = images.local_tag(slot, "ci", config)
    required(engine_image(tag) == manifest, "POC_RUNTIME_DERIVED_DRIFT")
    return {"reference": tag, "manifest": manifest}


def scan(runner, archive, sha):
    """Scan only the actual runtimes and record their exact identities."""
    tool = Path(os.environ["CDC_TRIVY"]).resolve(strict=True)
    required(
        tool.parent.parent == runner
        and tool.parent.name.startswith("cdc-trivy."),
        "POC_RUNTIME_TRIVY_OWNER",
    )
    rows = {}
    for slot, ref in EXTERNAL.items():
        stage = f"external-{slot}"
        print(f"POC_RUNTIME_STAGE={stage}", flush=True)
        hidden(*DOCKER, "pull", "--platform", "linux/amd64", ref)
        rows[slot] = {"reference": ref, "manifest": engine_image(ref)}
    print("POC_RUNTIME_STAGE=native", flush=True)
    rows["native"] = {"reference": NATIVE_TAG, "manifest": native(runner)}
    identifiers = tuple(row["manifest"] for row in rows.values())
    required(
        len(set(identifiers)) == len(identifiers), "POC_RUNTIME_DUPLICATE_ROLE"
    )
    print("POC_RUNTIME_STAGE=trivy", flush=True)
    with tempfile.TemporaryDirectory(dir=runner, prefix="cdc-poc-scan-") as d:
        output = Path(d)
        scanner = runpy.run_path(str(gate.SCANNER))
        db, reports = scanner["examine"](
            identifiers, scanner["tool_runner"](str(tool), output), output
        )
        gate.check_databases(db, datetime.now(UTC))
        required(len(reports) == len(identifiers), "POC_RUNTIME_SCAN_COUNT")
        for (slot, row), report in zip(rows.items(), reports, strict=True):
            print(f"POC_RUNTIME_SCAN_ROLE={slot}", flush=True)
            require_report(report, row["manifest"])
    for slot in ("kafka", "connect"):
        rows[slot] = derived(archive, slot)
    with (archive / "poc-runtime.json").open("x", encoding="utf-8") as fd:
        json.dump({"checkout": sha, "images": rows}, fd, sort_keys=True)
    for slot, row in rows.items():
        print(f"POC_RUNTIME_IMAGE_{slot.upper()}={row['manifest']}")
    print("POC_RUNTIME_CRITICAL=0")
    print("POC_RUNTIME_UPSTREAM_OCI_SIGNATURES=NOT_VERIFIED")


def receipt(archive, sha):
    """Reject stale receipts, scope drift, and all OCI substitution."""
    document = images.decode((archive / "poc-runtime.json").read_bytes())
    rows = document["images"]
    required(
        document.get("checkout") == sha and set(rows) == set(SCOPE.values()),
        "POC_RUNTIME_RECEIPT_SCOPE",
    )
    for slot, row in rows.items():
        if slot in EXTERNAL:
            expected = EXTERNAL[slot]
        elif slot == "native":
            expected = NATIVE_TAG
        else:
            required(row == derived(archive, slot), "POC_RUNTIME_RECEIPT_REF")
            continue
        required(
            row.get("reference") == expected
            and gate.digest(row.get("manifest"))
            and engine_image(expected) == row["manifest"],
            "POC_RUNTIME_RECEIPT_REF",
        )
    return rows


def expected_image(service, project, rows):
    """Map only allowed services to runtime references."""
    row = rows[SCOPE[service]]
    return (
        f"{project}-lakehouse"
        if SCOPE[service] == "native"
        else row["reference"]
    )


def check_compose(project, mode, rows, config):
    """Audit runtime service references and transitive startup dependencies."""
    services = config["services"]
    targets = set(SCOPE)
    if mode == "base":
        targets -= DIAGNOSTIC_SERVICES
    required(targets <= services.keys(), "POC_RUNTIME_SERVICE_MISSING")
    for service in targets:
        value = services[service]
        found, wanted = value["image"], expected_image(service, project, rows)
        required(
            canonical(found) == canonical(wanted)
            if SCOPE[service] in EXTERNAL
            else found == wanted,
            "POC_RUNTIME_SERVICE_REF",
        )
        required(
            set(value.get("depends_on", {})) <= targets
            and value.get("network_mode") != "host"
            and value.get("pull_policy") != "build",
            "POC_RUNTIME_UNAPPROVED_SERVICE",
        )
    required(
        engine_image(f"{project}-lakehouse") == rows["native"]["manifest"],
        "POC_RUNTIME_NATIVE_DRIFT",
    )


def main():
    """Do not run writes outside the owner-hosted disposable runner."""
    options = argparse.ArgumentParser()
    commands = options.add_subparsers(dest="mode", required=True)
    commands.add_parser("scan")
    commands.add_parser("bind").add_argument("project")
    compose = commands.add_parser("verify-compose")
    compose.add_argument("project")
    compose.add_argument("scope", choices=("base", "diagnostics"))
    container = commands.add_parser("verify-container")
    container.add_argument("project")
    container.add_argument("service", choices=sorted(SCOPE))
    container.add_argument("container")
    args = options.parse_args()
    os.umask(0o077)
    try:
        runner, archive, sha = hosted()
        if args.mode == "scan":
            scan(runner, archive, sha)
        else:
            project = args.project
            required(PROJECT.fullmatch(project), "POC_RUNTIME_PROJECT")
            rows = receipt(archive, sha)
            if args.mode == "bind":
                hidden(
                    *DOCKER,
                    "image",
                    "tag",
                    rows["native"]["manifest"],
                    f"{project}-lakehouse",
                )
                required(
                    engine_image(f"{project}-lakehouse")
                    == rows["native"]["manifest"],
                    "POC_RUNTIME_NATIVE_DRIFT",
                )
            elif args.mode == "verify-compose":
                data = sys.stdin.buffer.read(MAX_JSON + 1)
                check_compose(project, args.scope, rows, images.decode(data))
            else:
                required(
                    re.fullmatch(r"[a-f0-9]{12,64}", args.container),
                    "POC_RUNTIME_CONTAINER_ID",
                )
                actual = (
                    run(
                        *DOCKER,
                        "inspect",
                        "--format",
                        "{{.Image}}",
                        args.container,
                    )
                    .decode()
                    .strip()
                )
                required(
                    actual == rows[SCOPE[args.service]]["manifest"],
                    "POC_RUNTIME_CONTAINER_IMAGE",
                )
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        subprocess.SubprocessError,
    ) as err:
        reason = str(err)
        if not re.fullmatch(r"(?:POC_RUNTIME|TRIVY|SECURITY)_[A-Z_]+", reason):
            reason = "POC_RUNTIME_EVIDENCE_ERROR"
        print(reason, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
