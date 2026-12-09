"""One isolated PG/Trino acceptance; not a workflow or deployment."""

import base64
import gzip
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener

from scripts import cdc_infrastructure_images as images
from tests.integration.sqlserver import cdc_poc_runtime_images as runtime
from tests.integration.sqlserver.postgres_gosu_evidence import (
    VerifiedPostgresArchive,
    require_postgres_gosu_report,
)

ROOT = runtime.gate.ROOT
DOCKER = ("docker", "--context", "default")
TRINO = (
    "sha256:53ae4217c7cf8447d620ac5d84c3d1f5b1f60677d1fd369ee5b6572fb08bceae"
)
PG_BASE = (
    "sha256:68e33adb18d9962952f00d5e3b8644305e10e375f98dd652bf6ee6a1836314ba"
)
TOOLS = {
    "grype": (
        "anchore/grype",
        "v0.122.1",
        "grype_0.122.1_linux_amd64.tar.gz",
        "f1ba7e2917ee1395618de20a98da0aa7c0fb1788927797651047c50502a37538",
    ),
    "syft": (
        "anchore/syft",
        "v1.57.2",
        "syft_1.57.2_linux_amd64.tar.gz",
        "ad92bd3ec1b94a3df01d4d0aec199afa9c42b72e86da436ff5f837914d32706b",
    ),
    "trivy": (
        "aquasecurity/trivy",
        "v0.76.2",
        "trivy_0.76.2_Linux-64bit.tar.gz",
        "bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf",
    ),
}


def require(condition):
    if not condition:
        raise ValueError("PROOF_REJECTED")


def current(timestamp, hours=48):
    instant = datetime.fromisoformat(timestamp)
    now = datetime.now(UTC)
    return instant.utcoffset() is not None and (
        now - timedelta(hours=hours) <= instant <= now + timedelta(minutes=5)
    )


def guard():
    """Only run in an explicitly invoked clean GitHub-hosted checkout."""
    expected = {
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "GITHUB_REPOSITORY": "hiromura16/lakehouse-foundation-R",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
    }
    require(
        all(os.environ.get(k) == v for k, v in expected.items())
        and os.uname().machine == "x86_64"
        and not {"DOCKER_HOST", "DOCKER_CONTEXT"} & os.environ.keys()
        and os.environ.get("CDC_ONE_TIME_VALIDATE") == "approved"
    )
    sha = os.environ["GITHUB_SHA"]
    require(re.fullmatch(r"[0-9a-f]{40}", sha))
    env = {"PATH": os.defpath}
    for args, value in (
        (("rev-parse", "HEAD"), sha.encode() + b"\n"),
        (("status", "--porcelain", "--untracked-files=all"), b""),
    ):
        require(
            subprocess.check_output(
                ("git", *args),
                cwd=ROOT,
                env=env,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            == value
        )


def execute(env, *args, timeout=60, output=None, check=True):
    """Capture privately or drop command output; never print it."""
    if output is None:
        return subprocess.run(
            args,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=check,
            timeout=timeout,
        )
    with output.open("xb") as stdout:
        return subprocess.run(
            args,
            cwd=ROOT,
            env=env,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            check=check,
            timeout=timeout,
        )


def tool_file(directory, name):
    repo, version, filename, checksum = TOOLS[name]
    archive = directory / filename
    url = f"https://github.com/{repo}/releases/download/{version}/{filename}"
    with (
        build_opener(images.HttpsRedirect()).open(url, timeout=45) as response,
        archive.open("xb") as out,
    ):
        total = 0
        while block := response.read(1024 * 1024):
            total += len(block)
            require(total < 256 * 1024**2)
            out.write(block)
    with archive.open("rb") as raw:
        digest, unused = images.hash_stream(raw)
    require(digest == "sha256:" + checksum)
    binary = directory / name
    with tarfile.open(archive, "r:gz") as packed:
        entry = packed.getmember(name)
        require(entry.isfile() and not entry.issparse())
        require(0 < entry.size < 256 * 1024**2)
        with packed.extractfile(entry) as src, binary.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    binary.chmod(0o500)
    archive.unlink()
    return str(binary)


def hub_image(repo, planned_index, planned_leaf):
    """Return exact official Docker Hub manifest and config metadata."""
    query = urlencode(
        {
            "service": "registry.docker.io",
            "scope": f"repository:{repo}:pull",
        }
    )
    token = images.decode(
        images.request("https://auth.docker.io/token?" + query)
    )["token"]
    root = f"https://registry-1.docker.io/v2/{repo}"
    index = images.exact_blob(
        images.request(f"{root}/manifests/{planned_index}", token),
        planned_index,
    )
    leaf, size = images.amd64_descriptor(index)
    require(leaf == planned_leaf)
    manifest = images.exact_blob(
        images.request(f"{root}/manifests/{leaf}", token), leaf, size
    )
    cfg, size = images.descriptor(manifest["config"])
    cfg_data = images.exact_blob(
        images.request(f"{root}/blobs/{cfg}", token), cfg, size
    )
    images.platform(cfg_data)
    return manifest, cfg, cfg_data


def validate_grype_provider(providers):
    candidates = [p for p in providers if p["name"] == "hummingbird"]
    require(len(candidates) == 1)
    row = candidates[0]
    require(current(row["dateCaptured"]) and bool(row["inputDigest"]))
    return row["dateCaptured"], row["inputDigest"]


def pg_archive_proof(archive, layout, source):
    cfg_source = source[2]
    initial = images.layer_diff_ids(cfg_source)
    with archive.open("rb") as packed:
        digest, unused = images.hash_stream(packed)
    _, manifest, config = images.verify_archive(
        archive, digest.removeprefix("sha256:"), source_layers=initial
    )
    # The verifier above rejects symlinks, unsafe paths, alternative layouts,
    # unknown entries and unreferenced blobs; a private directory is used.
    layout.mkdir()
    with tarfile.open(archive, "r:") as packed:
        packed.extractall(layout, filter="data")
    blobs = layout / "blobs/sha256"
    meta = images.exact_blob(
        (blobs / config.split(":")[1]).read_bytes(), config
    )
    desc = images.exact_blob(
        (blobs / manifest.split(":")[1]).read_bytes(), manifest
    )
    diffs = images.layer_diff_ids(meta)
    require(
        len(diffs) == len(initial) + 1
        and meta["config"] == cfg_source["config"]
    )
    patch = desc["layers"][-1]
    with (blobs / patch["digest"].split(":")[1]).open("rb") as stream:
        require(patch["mediaType"].endswith("+gzip"))
        with (
            gzip.GzipFile(fileobj=stream) as gz,
            tarfile.open(fileobj=gz, mode="r|") as layer,
        ):
            binaries = 0
            for member in layer:
                name = member.name.removeprefix("./").rstrip("/")
                if member.isdir():
                    require(name in {"usr", "usr/local", "usr/local/bin"})
                    continue
                require(
                    name == "usr/local/bin/gosu"
                    and member.isfile()
                    and member.uid == member.gid == 0
                    and member.mode == 0o755
                    and 0 < member.size < 32 * 1024**2
                )
                binaries += 1
            require(binaries == 1)
    return VerifiedPostgresArchive(manifest, config, tuple(diffs))


def read_json(path):
    with path.open("rb") as stream:
        raw = stream.read(64 * 1024**2 + 1)
    require(0 < len(raw) <= 64 * 1024**2)
    return json.loads(raw, object_pairs_hook=images.unique)


def validate_trino_sbom(sbom, manifest, config, cfg):
    source = sbom["source"]["metadata"]
    # Syft's Stereoscope layer digest is the uncompressed OCI DiffID,
    # not the compressed blob digest in manifest.layers.
    diff_ids = images.layer_diff_ids(cfg)
    require(len(diff_ids) == len(manifest["layers"]))
    require(
        source["manifestDigest"] == TRINO
        and images.digest(base64.b64decode(source["manifest"], validate=True))
        == TRINO
        and images.digest(base64.b64decode(source["config"], validate=True))
        == config
        and [layer["digest"] for layer in source["layers"]] == diff_ids
        and source["architecture"] == cfg["architecture"] == "amd64"
        and source["os"] == cfg["os"] == "linux"
        and sbom["distro"]["id"] == "hummingbird"
    )
    packages = [pkg for pkg in sbom["artifacts"] if pkg["type"] == "rpm"]
    identities = {(pkg["id"], pkg["name"], pkg["version"]) for pkg in packages}
    require(
        bool(identities)
        and len(identities) == len(packages)
        and all(
            all(isinstance(v, str) and v for v in row) for row in identities
        )
    )
    return identities


def grype_db_identity(status):
    require(status["valid"] is True and current(status["built"]))
    return tuple(status[k] for k in ("schemaVersion", "built", "path"))


def validate_grype_report(doc, database, provenance, rpm_inventory):
    require(doc["distro"]["name"] == "hummingbird")
    db = doc["descriptor"]["db"]
    require(grype_db_identity(db["status"]) == database)
    provider = db["providers"]["hummingbird"]
    require((provider["captured"], provider["input"]) == provenance)
    require(not doc.get("ignoredMatches"))
    positives = 0
    for match in doc["matches"]:
        vulnerability = match["vulnerability"]
        severity = vulnerability["severity"].casefold()
        require(severity in {"negligible", "low", "medium", "high"})
        artifact = match["artifact"]
        if (
            vulnerability["namespace"]
            == "hummingbird:distro:hummingbird:rolling"
            and artifact["type"] == "rpm"
            and tuple(artifact[k] for k in ("id", "name", "version"))
            in rpm_inventory
        ):
            positives += 1
    # A copied distro string or an empty list is not RPM matcher evidence.
    require(positives > 0)


def verify_pg_manifests(call, tag, container, manifest):
    """Check typed local and launched descriptors, never legacy .Image."""
    for args in (
        (
            "image",
            "inspect",
            "--platform",
            "linux/amd64",
            "--format",
            "{{json .Descriptor}}",
            tag,
        ),
        (
            "inspect",
            "--type",
            "container",
            "--format",
            "{{json .ImageManifestDescriptor}}",
            container,
        ),
    ):
        doc = json.loads(call(*args).stdout, object_pairs_hook=images.unique)
        require(isinstance(doc, dict))
        require(
            doc["mediaType"] in {images.OCI_MANIFEST, images.DOCKER_MANIFEST}
        )
        digest, unused = images.descriptor(doc)
        require(digest == manifest)
    return manifest


def pg_lifecycle(env, directory, archive, proof, report):
    tag = directory.name + ":proof"
    resource = directory.name
    hba = directory / "pg_hba.conf"
    hba.write_text(
        "local all all trust\nhost all all 127.0.0.1/32 scram-sha-256\n"
    )
    hba.chmod(0o444)
    envfile = directory / "pg.env"
    envfile.write_text(
        "POSTGRES_DB=proof\nPOSTGRES_USER=proof\n"
        "POSTGRES_PASSWORD=" + os.urandom(18).hex() + "\n",
    )

    def call(*args, timeout=60, check=True):
        return execute(env, *DOCKER, *args, timeout=timeout, check=check)

    def verified_manifest():
        launched = verify_pg_manifests(call, tag, resource, proof.manifest)
        require_postgres_gosu_report(report, proof, launched)

    def sql(query, check=True):
        return call(
            "exec",
            resource,
            "sh",
            "-ec",
            'export PGPASSWORD="$POSTGRES_PASSWORD"; exec psql -h 127.0.0.1 '
            '-U proof -d proof -At -v ON_ERROR_STOP=1 -c "$1"',
            "--",
            query,
            timeout=12,
            check=check,
        )

    def ready():
        for unused in range(45):
            if sql("SELECT 1", check=False).returncode == 0:
                return
            time.sleep(2)
        raise ValueError("PROOF_PG_STARTUP")

    call("load", "-i", str(archive), timeout=240)
    try:
        call("volume", "create", resource)
        try:
            call(
                "run",
                "-d",
                "--name",
                resource,
                "--pull=never",
                "--network",
                "none",
                "--env-file",
                str(envfile),
                "--mount",
                f"src={resource},dst=/var/lib/postgresql",
                "--mount",
                f"type=bind,src={hba},dst=/proof.hba,readonly",
                tag,
                "postgres",
                "-c",
                "hba_file=/proof.hba",
            )
            verified_manifest()
            ready()
            require(sql("SHOW hba_file").stdout.strip() == b"/proof.hba")
            sql(
                "CREATE TABLE sentinel (id integer); "
                "INSERT INTO sentinel VALUES (23)"
            )
            call("restart", resource)
            verified_manifest()
            ready()
            require(sql("SELECT id FROM sentinel").stdout.strip() == b"23")
        finally:
            call("rm", "-f", resource)
    finally:
        call("volume", "rm", resource)
        call("image", "rm", tag)


def validation(directory):
    env = {
        "PATH": os.defpath,
        "HOME": str(directory),
        "TMPDIR": str(directory),
        "XDG_CONFIG_HOME": str(directory),
        "GRYPE_DB_AUTO_UPDATE": "false",
        "GRYPE_DB_REQUIRE_UPDATE_CHECK": "true",
        "GRYPE_DB_CACHE_DIR": str(directory / "grype-db"),
        "GRYPE_DB_MAX_ALLOWED_BUILT_AGE": "48h",
        "GRYPE_CHECK_FOR_APP_UPDATE": "false",
        "SYFT_CHECK_FOR_APP_UPDATE": "false",
    }

    def call(*args, **kwargs):
        return execute(env, *args, **kwargs).stdout

    print("PROOF_STAGE=GRYPE_PROVIDER", flush=True)
    grype = tool_file(directory, "grype")
    call(grype, "db", "update", timeout=300)

    def db_provenance():
        return validate_grype_provider(
            json.loads(call(grype, "db", "providers", "-o", "json"))
        )

    def db_status():
        return grype_db_identity(
            json.loads(call(grype, "db", "status", "-o", "json"))
        )

    provenance = db_provenance()
    database = db_status()

    if os.environ.get("CDC_ONE_TIME_SCOPE") != "trino":
        print("PROOF_STAGE=POSTGRES", flush=True)
        pg_pin = runtime.EXTERNAL["postgres"].rpartition("@")[2]
        source = hub_image("library/postgres", pg_pin, PG_BASE)
        require(not call(*DOCKER, "ps", "-aq").strip())
        builder_ref = (
            call(
                "python3",
                "scripts/cdc_infrastructure_images.py",
                "builder-ref",
            )
            .decode()
            .strip()
        )
        builder = directory.name + "-builder"
        archive = directory / "pg.tar"
        output = f"type=oci,compression=gzip,name={directory.name}:proof,"
        output += f"dest={archive}"
        call(
            *DOCKER,
            "buildx",
            "create",
            "--name",
            builder,
            "--driver",
            "docker-container",
            "--driver-opt",
            "image=" + builder_ref,
        )
        try:
            call(
                *DOCKER,
                "buildx",
                "build",
                "--builder",
                builder,
                "--platform",
                "linux/amd64",
                "--provenance=false",
                "--sbom=false",
                "-f",
                "infra/cdc-infrastructure/postgres-gosu/Dockerfile",
                "--output",
                output,
                ".",
                timeout=600,
            )
        finally:
            call(*DOCKER, "buildx", "rm", builder)
        layout = directory / "pg-layout"
        proof = pg_archive_proof(archive, layout, source)
        trivy = tool_file(directory, "trivy")
        config_file = directory / "trivy-config.yaml"
        config_file.write_text("{}\n")
        (directory / "no-exclusions.yaml").write_text("{}\n")

        def run(*args, timeout=90):
            return call(
                trivy, "--config", str(config_file), *args, timeout=timeout
            )

        cache = str(directory / "cache")
        require(
            json.loads(run("--version", "--format", "json"))["Version"]
            == "0.76.2"
        )
        for option in ("--download-db-only", "--download-java-db-only"):
            run("image", "--cache-dir", cache, "--no-progress", option)
        meta = json.loads(
            run("--cache-dir", cache, "--version", "--format", "json")
        )
        runtime.gate.check_databases(meta, datetime.now(UTC))
        raw = run(
            "image",
            "--cache-dir",
            cache,
            "--no-progress",
            "--skip-db-update",
            "--skip-java-db-update",
            "--skip-version-check",
            "--cache-backend",
            "memory",
            "--scanners",
            "vuln",
            "--pkg-types",
            "os,library",
            "--severity",
            "HIGH,CRITICAL",
            "--list-all-pkgs",
            "--ignorefile",
            str(directory / "no-exclusions.yaml"),
            "--format",
            "json",
            "--input",
            str(layout),
            timeout=360,
        )
        report = json.loads(raw, object_pairs_hook=images.unique)
        # Validate before startup; recheck the engine manifest at runtime.
        require_postgres_gosu_report(report, proof, proof.manifest)
        pg_lifecycle(env, directory, archive, proof, report)
        print("PROOF_POSTGRES=SCANNED_STARTED_RESTARTED", flush=True)

    print("PROOF_STAGE=TRINO", flush=True)
    trino_pin = runtime.EXTERNAL["trino"].rpartition("@")[2]
    print("PROOF_STAGE=TRINO_REGISTRY", flush=True)
    manifest, config, cfg = hub_image("trinodb/trino", trino_pin, TRINO)
    sbom = directory / "trino.sbom"
    syft = tool_file(directory, "syft")
    print("PROOF_STAGE=TRINO_SYFT", flush=True)
    call(
        syft,
        "scan",
        "--from",
        "registry",
        "--platform",
        "linux/amd64",
        f"docker.io/trinodb/trino@{TRINO}",
        "-o",
        "syft-json",
        timeout=600,
        output=sbom,
    )
    print("PROOF_STAGE=TRINO_SBOM", flush=True)
    inventory = validate_trino_sbom(read_json(sbom), manifest, config, cfg)
    sbom.chmod(0o400)
    with sbom.open("rb") as data:
        checksum = images.hash_stream(data)
    report_path = directory / "trino.grype"
    print("PROOF_STAGE=TRINO_GRYPE", flush=True)
    call(grype, f"sbom:{sbom}", "-o", "json", timeout=360, output=report_path)
    with sbom.open("rb") as data:
        require(images.hash_stream(data) == checksum)
    require(db_provenance() == provenance and db_status() == database)
    print("PROOF_STAGE=TRINO_POLICY", flush=True)
    validate_grype_report(
        read_json(report_path), database, provenance, inventory
    )
    print("PROOF_TRINO=HUMMINGBIRD_RPM_SCANNED", flush=True)


def main():
    os.umask(0o077)
    try:
        guard()
        with tempfile.TemporaryDirectory(
            dir=Path(os.environ["RUNNER_TEMP"]).resolve(strict=True),
            prefix="cdc-validation-",
        ) as directory:
            validation(Path(directory).resolve())
    except (
        AttributeError,
        OSError,
        ValueError,
        RecursionError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ):
        print("PROOF_RESULT=FAILED", flush=True)
        return 1
    print("PROOF_RESULT=PASS", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
