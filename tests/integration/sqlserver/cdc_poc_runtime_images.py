"""Scope Hosted #90 security evidence to its actual synthetic OCI runtime."""

import argparse
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlencode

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
# Public evidence from exact-digest lookups, not a signature gate. The
# storage pair was cryptographically verified with Cosign 3.1.6, GitHub OIDC
# and seaweedfs/seaweedfs container_release_unified.yml@refs/tags/4.55.
# SQL Server has matching Notary subject descriptors, not a verified signer.
# Reusing either label after a digest change would misstate the evidence.
PUBLISHER_EVIDENCE = {
    "storage": (
        (
            "sha256:"
            "7ca46aeae2f223b37e5d91593c17ab37738eec6df6ab69b48a0487f7643342b9"
        ),
        (
            "sha256:"
            "340bc0cbb1eb0da6472bd45a7225dd9a48bae6d72771c98ead52200b5abd4352"
        ),
        "PRIOR_VERIFIED_EXACT",
    ),
    "sqlserver": (
        (
            "sha256:"
            "11927f5edc5122658e90b3a80ee36e8aef779310bf771415c1d89271859c73fd"
        ),
        (
            "sha256:"
            "11927f5edc5122658e90b3a80ee36e8aef779310bf771415c1d89271859c73fd"
        ),
        "ATTACHMENT_NOT_VERIFIED",
    ),
}
# OS inventory is mandatory. Recognizable application forms are
# reported in Base PoC; Diagnostics still requires them.
COVERAGE = {
    "postgres": ("alpine", {"gobinary"}),
    "catalog": ("debian", {"rustbinary"}),
    "storage": ("alpine", {"gobinary"}),
    "sqlserver": ("ubuntu", set()),
    "trino": ("redhat", {"jar"}),
    "pgadmin": ("alpine", {"python-pkg"}),
    "native": ("debian", {"python-pkg"}),
}
TRINO_484_POC_PIN = (
    "docker.io/trinodb/trino:484@sha256:"
    "0d22d9d4333a49dbb3194118d9a14e6726ed90f7eb76afdfe883df90a8b6ece1"
)
TRINO_484_POC_CONFIG = (
    "sha256:8ea1797ec59a6a47ce2bc8f82494b77d770ba11d820a2614c71752b8a4851bbd"
)
PG_EXCEPTION_INDEX = (
    "docker.io/library/postgres:18.7-alpine3.24@sha256:"
    "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71"
)
PG_EXCEPTION_LEAF = (
    "docker.io/library/postgres@sha256:"
    "68e33adb18d9962952f00d5e3b8644305e10e375f98dd652bf6ee6a1836314ba"
)
PG_EXCEPTION_CONFIG = (
    "sha256:4ea77c7055dec6a632156aa2cd9f1abaaedeba5f812f104f4e9e1ac37363469b"
)
PG_EXCEPTION_CVE = "CVE-2025-68121"
PG_EXCEPTION_EXPIRES = datetime(2026, 12, 30, 6, 2, tzinfo=UTC)
# CISA mirror baseline 6ab8ccf5e6c78616731a61ebe931c5f8bb7d238b was
# 2026.12.08 (1815 entries); recheck the current official catalog per run.
CISA_KEV = (
    "https://www.cisa.gov/sites/default/files/feeds/"
    "known_exploited_vulnerabilities.json"
)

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


def external_pull_failure(stderr):
    """Classify known Docker failures without printing raw stderr."""
    stderr = stderr.lower()
    if b"no space left on device" in stderr:
        return "POC_RUNTIME_EXTERNAL_PULL_DISK"
    if b"toomanyrequests" in stderr or b"429 too many requests" in stderr:
        return "POC_RUNTIME_EXTERNAL_PULL_RATE_LIMIT"
    if b"manifest unknown" in stderr:
        return "POC_RUNTIME_EXTERNAL_PULL_MANIFEST"
    if b"context deadline exceeded" in stderr or b"i/o timeout" in stderr:
        return "POC_RUNTIME_EXTERNAL_PULL_NETWORK_TIMEOUT"
    return "POC_RUNTIME_EXTERNAL_PULL_EXIT"


def external_runtime(slot, reference):
    """Obtain the exact digest, with bounded and redacted diagnostics."""
    # Trino is the large final registry image. Give its one immutable pull
    # more room inside the existing job limit; no retry or tag fallback.
    timeout = 240 if slot == "trino" else 90
    with tempfile.TemporaryFile() as diagnostic:
        try:
            subprocess.run(
                (*DOCKER, "pull", "--platform", "linux/amd64", reference),
                cwd=gate.ROOT,
                stdout=subprocess.DEVNULL,
                stderr=diagnostic,
                check=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as err:
            raise ValueError("POC_RUNTIME_EXTERNAL_PULL_TIMEOUT") from err
        except subprocess.CalledProcessError as err:
            diagnostic.seek(max(0, diagnostic.tell() - 4096))
            reason = external_pull_failure(diagnostic.read(4096))
            raise ValueError(reason) from err
        except OSError as err:
            raise ValueError("POC_RUNTIME_EXTERNAL_PULL_EXEC") from err
    try:
        return engine_image(reference)
    except subprocess.TimeoutExpired as err:
        raise ValueError("POC_RUNTIME_EXTERNAL_INSPECT_TIMEOUT") from err
    except subprocess.CalledProcessError as err:
        raise ValueError("POC_RUNTIME_EXTERNAL_INSPECT_EXIT") from err
    except OSError as err:
        raise ValueError("POC_RUNTIME_EXTERNAL_INSPECT_EXEC") from err
    except (
        UnicodeError,
        json.JSONDecodeError,
        TypeError,
        AttributeError,
    ) as err:
        raise ValueError("POC_RUNTIME_EXTERNAL_INSPECT_SCHEMA") from err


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


def kev_allows(now, fetch=images.request):
    """Fail closed on missing, malformed, stale, or matching official KEV."""
    try:
        catalog = images.decode(fetch(CISA_KEV))
        released = datetime.fromisoformat(catalog["dateReleased"])
        entries = catalog["vulnerabilities"]
        require_count = catalog["count"]
        ids = [entry["cveID"] for entry in entries]
        return (
            released.tzinfo is not None
            and date(2026, 12, 8) <= released.date() <= now.date()
            and type(require_count) is int
            and require_count >= 1815
            and require_count == len(ids) == len(set(ids))
            and all(re.fullmatch(r"CVE-[0-9]{4}-[0-9]{4,}", v) for v in ids)
            and PG_EXCEPTION_CVE not in ids
        )
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        return False


def pg_poc_exception_context():
    """Accept only the protected Hosted pull_request context for #90."""
    return (
        os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        and os.environ.get("CDC_POC_PR_NUMBER") == "90"
        and os.environ.get("GITHUB_REPOSITORY")
        == "hiromura16/lakehouse-foundation-R"
    )


def pg_poc_exception(slot, ident, remote, mode, now):
    """Ask no exception for any image other than the exact PoC pin."""
    return (
        pg_poc_exception_context()
        and slot == "postgres"
        and mode == "base"
        and EXTERNAL.get(slot) == PG_EXCEPTION_INDEX
        and ident == PG_EXCEPTION_CONFIG
        and remote is not None
        and remote[:2] == (PG_EXCEPTION_LEAF, PG_EXCEPTION_CONFIG)
        and now < PG_EXCEPTION_EXPIRES
    )


def trino_poc_os_context():
    """Record the exact Trino OS gap in authorized same-repo PoCs."""
    return (
        os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        and os.environ.get("CDC_POC_PR_NUMBER") in {"90", "94"}
        and os.environ.get("GITHUB_REPOSITORY")
        == "hiromura16/lakehouse-foundation-R"
        and os.environ.get("CDC_POC_TRINO_OS_SCOPE") == "true"
        and EXTERNAL["trino"] == TRINO_484_POC_PIN
    )


def trino_poc_os_gap(slot, ident, remote, mode, record, raw):
    """Allow only the observed unsupported OS on exact Trino 484 AMD64."""
    return (
        slot == "trino"
        and mode == "base"
        and trino_poc_os_context()
        and remote is not None
        and remote[1] == ident == TRINO_484_POC_CONFIG
        and record.get("os") == "none"
        and record.get("os_scanned") is False
        and raw["Metadata"].get("OS") == {"Family": "none", "Name": ""}
    )


def enforce_runtime_counts(raw, counts, raw_types, exception, now):
    """Allow one approved occurrence, without mutating measured counts."""
    if not exception:
        gate.require_counts(counts, raw_types)
        return 0, 0
    findings = []
    target_keys = ("Target", "Class", "Type")
    vuln_keys = (
        "VulnerabilityID",
        "PkgName",
        "InstalledVersion",
        "FixedVersion",
        "SeveritySource",
    )
    for result in raw["Results"]:
        for finding in result.get("Vulnerabilities") or ():
            if finding["Severity"] == "CRITICAL":
                findings.append(
                    (
                        tuple(result[k] for k in target_keys),
                        tuple(finding.get(k) for k in vuln_keys),
                    )
                )
    approved = (
        ("usr/local/bin/gosu", "lang-pkgs", "gobinary"),
        (
            PG_EXCEPTION_CVE,
            "stdlib",
            "v1.24.6",
            "1.24.13, 1.25.7, 1.26.0-rc.3",
            "nvd",
        ),
    )
    if findings != [approved]:
        gate.require_counts(counts, raw_types)
        return 0, 0
    required(kev_allows(now), "POC_RUNTIME_EXCEPTION_KEV_BLOCKED")
    critical = counts["gobinary"]["CRITICAL"]
    required(
        critical == {"fix_available": 1, "no_fix_listed": 0}
        and type(critical["fix_available"]) is int
        and type(critical["no_fix_listed"]) is int,
        "POC_RUNTIME_EXCEPTION_COUNT",
    )
    remaining = {
        **counts,
        "gobinary": {
            **counts["gobinary"],
            "CRITICAL": {"fix_available": 0, "no_fix_listed": 0},
        },
    }
    gate.require_counts(remaining, raw_types)
    return 1, 1


def require_report(
    slot,
    record,
    ident,
    raw,
    exception=False,
    now=None,
    observe_language=False,
    trino_os_gap=False,
):
    """Require the fixed role inventory in the underlying report."""
    expected_os, libraries = COVERAGE[slot]
    family = record.get("os")
    if trino_os_gap:
        required(slot == "trino", "POC_RUNTIME_SCAN_COVERAGE")
        libraries |= {"gobinary"}
    assessed = (
        record.get("os_scanned") is True
        and isinstance(family, str)
        and bool(family)
        and (expected_os is None or family == expected_os)
    )
    required(
        record.get("image_id") == ident
        and "error" not in record
        and (assessed or trino_os_gap)
        and bool(record.get("counts")),
        "POC_RUNTIME_SCAN_COVERAGE",
    )
    meta = raw["Metadata"]
    required(
        meta["ImageID"] == ident
        and (meta["ImageConfig"]["os"], meta["ImageConfig"]["architecture"])
        == ("linux", "amd64")
        and (meta.get("OS") or {}).get("Family") == family,
        "POC_RUNTIME_SCAN_IDENTITY",
    )
    inventory = set()
    raw_types = set()
    for entry in raw["Results"]:
        kind, kind_type = entry["Class"], entry["Type"]
        required(
            (kind == "lang-pkgs" and kind_type in libraries)
            if trino_os_gap
            else (
                (kind == "os-pkgs" and kind_type == family)
                or kind == "lang-pkgs"
            ),
            "POC_RUNTIME_SCAN_CLASS",
        )
        raw_types.add(kind_type)
        inventory_data = entry.get("Packages", [])
        required(
            isinstance(inventory_data, list)
            and all(
                isinstance(row, dict)
                and isinstance(row.get("Name"), str)
                and bool(row["Name"])
                for row in inventory_data
            ),
            "POC_RUNTIME_SCAN_PACKAGE_SHAPE",
        )
        if inventory_data:
            inventory.add((kind, kind_type))
    language_seen = {("lang-pkgs", kind) for kind in libraries} <= inventory
    required(
        (trino_os_gap or ("os-pkgs", family) in inventory)
        and (language_seen or (observe_language and not trino_os_gap))
        and set(record["counts"]) == raw_types,
        "POC_RUNTIME_SCAN_COVERAGE",
    )
    detected, accepted = enforce_runtime_counts(
        raw, record["counts"], raw_types, exception, now
    )
    if not libraries:
        language = "NOT_APPLICABLE"
    else:
        language = "OBSERVED" if language_seen else "NOT_OBSERVED"
    return detected, accepted, language


def derived(archive, slot, *, inspect_engine=True):
    """Recheck the same exact broker/Connect OCI accepted by the prior gate."""
    archive_row = json.loads((archive / f"{slot}.json").read_bytes())
    manifest, config = archive_row["manifest"], archive_row["config"]
    required(
        gate.digest(manifest) and gate.digest(config),
        "POC_RUNTIME_DERIVED_RECEIPT",
    )
    tag = images.local_tag(slot, "ci", config)
    if inspect_engine:
        required(engine_image(tag) == manifest, "POC_RUNTIME_DERIVED_DRIFT")
    return {"reference": tag, "manifest": manifest}


def private_receipt(path, reason):
    """Read only small owner-only regular evidence in the runner directory."""
    mode = path.lstat()
    required(
        stat.S_ISREG(mode.st_mode)
        and mode.st_uid == os.getuid()
        and mode.st_mode & 0o077 == 0
        and mode.st_size <= MAX_JSON,
        reason,
    )
    return images.decode(path.read_bytes())


def verified_pair(archive, sha, *, inspect_engine=True):
    """Bind the two earlier mandatory coverage decisions to this checkout."""
    path = archive / "poc-derived-security.json"
    document = private_receipt(path, "POC_RUNTIME_DERIVED_RECEIPT")
    pair = {
        slot: derived(archive, slot, inspect_engine=inspect_engine)
        for slot in ("kafka", "connect")
    }
    expected = {
        "checkout": sha,
        "manifests": {name: row["manifest"] for name, row in pair.items()},
    }
    required(
        document == expected,
        "POC_RUNTIME_DERIVED_RECEIPT",
    )
    return pair


def expected_slots(mode):
    """The optional UI only belongs to a deliberately scanned run."""
    required(mode in {"base", "diagnostics"}, "POC_RUNTIME_RECEIPT_SCOPE")
    slots = set(SCOPE.values())
    if mode == "base":
        slots.remove("pgadmin")
    return slots


def publisher_evidence(slot, row):
    """Report known exact evidence independently of mandatory scan results."""
    if slot not in EXTERNAL:
        return "DERIVED_LOCAL"
    prior = PUBLISHER_EVIDENCE.get(slot)
    if prior and (row["reference"].rpartition("@")[2], row["manifest"]) == (
        prior[0],
        prior[1],
    ):
        return prior[2]
    return "NOT_VERIFIED"


def registry_scan_inputs(reference, manifest, fetch=images.request):
    """Bind the official index, exact leaf, and config to their bytes."""
    canonical_ref = canonical(reference)
    origin, pinned = canonical_ref.split("@")
    host, repo = origin.split("/", 1)
    required(
        reference in EXTERNAL.values()
        and host in {"docker.io", "quay.io", "mcr.microsoft.com"},
        "POC_RUNTIME_SCAN_REGISTRY_ORIGIN",
    )
    token = None
    if host == "docker.io":
        options = {
            "service": "registry.docker.io",
            "scope": f"repository:{repo}:pull",
        }
        auth = images.decode(
            fetch("https://auth.docker.io/token?" + urlencode(options))
        )
        token = auth.get("token")
        required(
            isinstance(token, str) and bool(token) and token.isascii(),
            "POC_RUNTIME_SCAN_REGISTRY_ORIGIN",
        )
        host = "registry-1.docker.io"
    base = f"https://{host}/v2/{repo}"
    initial = images.exact_blob(
        fetch(f"{base}/manifests/{pinned}", token), pinned
    )
    if initial.get("mediaType") in (images.OCI_INDEX, images.DOCKER_INDEX):
        images.check_index(initial)
        child, size = images.amd64_descriptor(initial)
        required(child == manifest, "POC_RUNTIME_SCAN_REGISTRY_LEAF")
        leaf = images.exact_blob(
            fetch(f"{base}/manifests/{child}", token), child, size
        )
    else:
        required(pinned == manifest, "POC_RUNTIME_SCAN_REGISTRY_LEAF")
        leaf = initial
    required(
        leaf.get("schemaVersion") == 2
        and leaf.get("mediaType")
        in (images.OCI_MANIFEST, images.DOCKER_MANIFEST),
        "POC_RUNTIME_SCAN_REGISTRY_LEAF",
    )
    config, size = images.descriptor(leaf["config"])
    raw = images.exact_blob(
        fetch(f"{base}/blobs/{config}", token), config, size
    )
    images.platform(raw)
    diffs = images.layer_diff_ids(raw)
    required(
        len(leaf["layers"]) == len(diffs),
        "POC_RUNTIME_SCAN_REGISTRY_LAYERS",
    )
    return (f"{origin}@{manifest}", config, diffs)


def route_scan(invoke, remote_by_config):
    """Select a verified leaf only instead of a Docker save of an index."""

    def wrapped(*argv, **kwargs):
        if argv and argv[-1] in remote_by_config:
            source = argv.index("--image-src")
            required(
                argv[0] == "image" and argv[source + 1] == "docker",
                "POC_RUNTIME_SCAN_ROUTE",
            )
            rest_start = source + 2
            return invoke(
                *argv[: source + 1],
                "remote",
                *argv[rest_start:-1],
                "--platform",
                "linux/amd64",
                remote_by_config[argv[-1]],
                **kwargs,
            )
        return invoke(*argv, **kwargs)

    return wrapped


def validate_scan_record(
    slot, ident, report, path, parse, remote=None, mode=None
):
    """Distinguish scanner failure boundaries without exposing its output."""
    if "error" in report:
        reasons = {
            "TimeoutExpired": "POC_RUNTIME_SCAN_PROCESS_TIMEOUT",
            "CalledProcessError": "POC_RUNTIME_SCAN_PROCESS_EXIT",
            "KeyError": "POC_RUNTIME_SCAN_RESULT_FIELD",
            "TypeError": "POC_RUNTIME_SCAN_RESULT_SHAPE",
            "JSONDecodeError": "POC_RUNTIME_SCAN_RESULT_JSON",
        }
        kind = report["error"]
        if kind != "ValueError":
            raise ValueError(
                reasons.get(kind, "POC_RUNTIME_SCAN_RESULT_ERROR")
            )
        # Some fixed report-parser ValueErrors are retained only as a type in
        # the shared scanner. Recover those reasons from the private report.
    try:
        metadata = path.lstat()
        required(
            stat.S_ISREG(metadata.st_mode), "POC_RUNTIME_SCAN_RECORD_TYPE"
        )
        required(
            0 < metadata.st_size <= 128 * 1024**2,
            "POC_RUNTIME_SCAN_RECORD_SIZE",
        )
        payload = path.read_bytes()
    except FileNotFoundError as err:
        raise ValueError("POC_RUNTIME_SCAN_RECORD_MISSING") from err
    except OSError as err:
        raise ValueError("POC_RUNTIME_SCAN_RECORD_READ") from err
    try:
        raw = json.loads(payload)
        recomputed = parse(raw, ident)
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError("POC_RUNTIME_SCAN_RESULT_JSON") from err
    except KeyError as err:
        raise ValueError("POC_RUNTIME_SCAN_RESULT_FIELD") from err
    except TypeError as err:
        raise ValueError("POC_RUNTIME_SCAN_RESULT_SHAPE") from err
    except ValueError as err:
        severity_error = "POC_RUNTIME_SCAN_SEVERITY_UNEXPECTED"
        reasons = {
            "IMAGE_ID_CHANGED": "POC_RUNTIME_SCAN_IMAGE_ID_CHANGED",
            "IMAGE_SCAN_SEVERITY_UNEXPECTED": severity_error,
        }
        reason = reasons.get(str(err), "POC_RUNTIME_SCAN_RESULT_ERROR")
        raise ValueError(reason) from err
    required(
        "error" not in report
        and all(report.get(k) == v for k, v in recomputed.items()),
        "POC_RUNTIME_SCAN_RECORD_MISMATCH",
    )
    try:
        if remote is not None:
            leaf, config, diffs = remote
            metadata = raw["Metadata"]
            refs = metadata.get("RepoDigests")
            required(
                isinstance(refs, list)
                and len(refs) == 1
                and canonical(refs[0]) == leaf
                and ident == config,
                "POC_RUNTIME_SCAN_REMOTE_IDENTITY",
            )
            required(
                metadata.get("DiffIDs") == diffs
                and images.layer_diff_ids(metadata["ImageConfig"]) == diffs,
                "POC_RUNTIME_SCAN_REMOTE_LAYERS",
            )
        now = datetime.now(UTC)
        return require_report(
            slot,
            report,
            ident,
            raw,
            exception=pg_poc_exception(slot, ident, remote, mode, now),
            now=now,
            observe_language=mode == "base",
            trino_os_gap=trino_poc_os_gap(
                slot, ident, remote, mode, report, raw
            ),
        )
    except KeyError as err:
        raise ValueError("POC_RUNTIME_SCAN_RESULT_FIELD") from err
    except TypeError as err:
        raise ValueError("POC_RUNTIME_SCAN_RESULT_SHAPE") from err


def scan(runner, archive, sha, mode):
    """Scan only the actual runtimes and record their exact identities."""
    tool = Path(os.environ["CDC_TRIVY"]).resolve(strict=True)
    required(
        tool.parent.parent == runner
        and tool.parent.name.startswith("cdc-trivy."),
        "POC_RUNTIME_TRIVY_OWNER",
    )
    pair = verified_pair(archive, sha)
    rows = {}
    slots = expected_slots(mode)
    for slot, ref in EXTERNAL.items():
        if slot not in slots:
            continue
        stage = f"external-{slot}"
        print(f"POC_RUNTIME_STAGE={stage}", flush=True)
        rows[slot] = {
            "reference": ref,
            "manifest": external_runtime(slot, ref),
        }
    print("POC_RUNTIME_STAGE=native", flush=True)
    rows["native"] = {"reference": NATIVE_TAG, "manifest": native(runner)}
    identifiers = tuple(row["manifest"] for row in rows.values())
    required(
        len(set(identifiers)) == len(identifiers), "POC_RUNTIME_DUPLICATE_ROLE"
    )
    for slot, row in (*rows.items(), *pair.items()):
        status = publisher_evidence(slot, row)
        print(f"POC_RUNTIME_PUBLISHER_{slot.upper()}={status}", flush=True)
    remotes = {}
    for slot, row in rows.items():
        if slot not in EXTERNAL:
            continue
        print(f"POC_RUNTIME_SCAN_ROLE={slot}", flush=True)
        try:
            proof = registry_scan_inputs(row["reference"], row["manifest"])
        except (OSError, ValueError, TypeError, KeyError) as err:
            raise ValueError("POC_RUNTIME_SCAN_REGISTRY_PROOF") from err
        inspected = run(
            *DOCKER,
            "image",
            "inspect",
            "--platform",
            "linux/amd64",
            "--format",
            "{{json .RootFS.Layers}}",
            row["reference"],
        )
        required(
            json.loads(inspected) == proof[2]
            and engine_image(row["reference"]) == row["manifest"],
            "POC_RUNTIME_SCAN_LOCAL_LAYERS",
        )
        remotes[slot] = proof
    scans = {
        slot: remotes[slot][1] if slot in remotes else row["manifest"]
        for slot, row in rows.items()
    }
    required(
        len(set(scans.values())) == len(scans),
        "POC_RUNTIME_SCAN_DUPLICATE_IDENTITY",
    )
    detected = accepted = 0
    trino_os = "ASSESSED"
    print("POC_RUNTIME_STAGE=trivy", flush=True)
    with tempfile.TemporaryDirectory(dir=runner, prefix="cdc-poc-scan-") as d:
        output = Path(d)
        scanner = runpy.run_path(str(gate.SCANNER))
        db, reports = scanner["examine"](
            tuple(scans.values()),
            route_scan(
                scanner["tool_runner"](str(tool), output),
                {value[1]: value[0] for value in remotes.values()},
            ),
            output,
        )
        gate.check_databases(db, datetime.now(UTC))
        required(len(reports) == len(identifiers), "POC_RUNTIME_SCAN_COUNT")
        for index, ((slot, ident), report) in enumerate(
            zip(scans.items(), reports, strict=True), start=1
        ):
            print(f"POC_RUNTIME_SCAN_ROLE={slot}", flush=True)
            path = output / f"image-{index:02d}.json"
            observed, waived, language = validate_scan_record(
                slot,
                ident,
                report,
                path,
                scanner["scan_report"],
                remote=remotes.get(slot),
                mode=mode,
            )
            if slot == "trino" and report.get("os_scanned") is False:
                trino_os = "NOT_ASSESSED"
            detected += observed
            accepted += waived
            print(
                f"POC_RUNTIME_LANGUAGE_{slot.upper()}={language}",
                flush=True,
            )
    rows.update(pair)
    with (archive / "poc-runtime.json").open("x", encoding="utf-8") as fd:
        json.dump(
            {
                "checkout": sha,
                "scope": mode,
                "images": rows,
                "trino_os": trino_os,
                # Scanner ImageID is the config, not the Engine manifest ID.
                "trino_scan_config": remotes["trino"][1],
            },
            fd,
            sort_keys=True,
        )
    for slot, row in rows.items():
        print(f"POC_RUNTIME_IMAGE_{slot.upper()}={row['manifest']}")
    print(f"POC_RUNTIME_TRINO_OS_COVERAGE={trino_os}")
    print(f"POC_RUNTIME_CRITICAL_DETECTED={detected}")
    print(f"POC_RUNTIME_CRITICAL_ACCEPTED_EXCEPTION={accepted}")
    print("POC_RUNTIME_CRITICAL_UNACCEPTED=0")
    if accepted:
        print(f"POC_RUNTIME_CRITICAL_EXCEPTION={PG_EXCEPTION_CVE}")
    else:
        print("POC_RUNTIME_CRITICAL=0")


def receipt(archive, sha, *, post_start=False):
    """Reject stale receipts, scope drift, and all OCI substitution."""
    path = archive / "poc-runtime.json"
    document = private_receipt(path, "POC_RUNTIME_RECEIPT_SCOPE")
    rows = document["images"]
    mode = document.get("scope")
    trino_os = document.get("trino_os")
    required(
        document.get("checkout") == sha
        and set(rows) == expected_slots(mode)
        and (
            trino_os == "ASSESSED"
            or (
                trino_os == "NOT_ASSESSED"
                and mode == "base"
                and trino_poc_os_context()
                and document.get("trino_scan_config") == TRINO_484_POC_CONFIG
            )
        ),
        "POC_RUNTIME_RECEIPT_SCOPE",
    )
    # For the explicitly scoped post-start path the preflight has already
    # checked live Engine images. Recheck receipt provenance, not the daemon.
    inspect_engine = not (post_start and pr90_compose_ownership_scope(rows))
    pair = verified_pair(archive, sha, inspect_engine=inspect_engine)
    for slot, row in rows.items():
        if slot in EXTERNAL:
            expected = EXTERNAL[slot]
        elif slot == "native":
            expected = NATIVE_TAG
        else:
            required(row == pair[slot], "POC_RUNTIME_RECEIPT_REF")
            continue
        required(
            row.get("reference") == expected
            and gate.digest(row.get("manifest"))
            and (
                not inspect_engine or engine_image(expected) == row["manifest"]
            ),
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
    else:
        required("pgadmin" in rows, "POC_RUNTIME_DIAGNOSTIC_SCOPE")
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


def pr90_compose_ownership_scope(rows):
    """Owner-authorized post-start ownership check for the base PoC."""
    return (
        pg_poc_exception_context()
        and os.environ.get("CDC_POC_TRINO_OS_SCOPE") == "true"
        and set(rows) == expected_slots("base")
    )


def verify_container(project, service, container, rows):
    """Check ownership and, outside the scoped PR90 run, the manifest."""
    required(
        re.fullmatch(r"[a-f0-9]{12,64}", container), "POC_RUNTIME_CONTAINER_ID"
    )
    ownership_only = pr90_compose_ownership_scope(rows)
    labels = (
        '{{json (index .Config.Labels "com.docker.compose.project")}}',
        '{{json (index .Config.Labels "com.docker.compose.service")}}',
    )
    fields = (
        labels
        if ownership_only
        else ("{{json .ImageManifestDescriptor}}", *labels)
    )
    fmt = "\n".join(fields)
    raw = run(
        *DOCKER, "inspect", "--type", "container", "--format", fmt, container
    ).splitlines()
    required(len(raw) == len(fields), "POC_RUNTIME_CONTAINER_IMAGE")
    parsed = tuple(map(json.loads, raw))
    owner, role = parsed[-2:]
    required(
        SCOPE[service] in rows and (owner, role) == (project, service),
        "POC_RUNTIME_CONTAINER_IMAGE",
    )
    if ownership_only:
        return
    observed = parsed[0]
    # Generic Engine .Image may name the index instead of the selected leaf.
    descriptor = observed
    required(
        isinstance(descriptor, dict)
        and descriptor.get("mediaType")
        in {images.OCI_MANIFEST, images.DOCKER_MANIFEST}
        and gate.digest(descriptor.get("digest"))
        and descriptor["digest"] == rows[SCOPE[service]]["manifest"],
        "POC_RUNTIME_CONTAINER_IMAGE",
    )


def main():
    """Do not run writes outside the owner-hosted disposable runner."""
    options = argparse.ArgumentParser()
    commands = options.add_subparsers(dest="mode", required=True)
    commands.add_parser("scan").add_argument(
        "--diagnostics", action="store_true"
    )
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
            scan(
                runner,
                archive,
                sha,
                "diagnostics" if args.diagnostics else "base",
            )
        else:
            project = args.project
            required(PROJECT.fullmatch(project), "POC_RUNTIME_PROJECT")
            rows = receipt(
                archive, sha, post_start=args.mode == "verify-container"
            )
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
                if pr90_compose_ownership_scope(rows):
                    print("POC_RUNTIME_CONTAINER_PROOF=COMPOSE_OWNERSHIP")
            elif args.mode == "verify-compose":
                data = sys.stdin.buffer.read(MAX_JSON + 1)
                check_compose(project, args.scope, rows, images.decode(data))
            else:
                verify_container(project, args.service, args.container, rows)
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
