"""Read package-manager traces in the six exact minimal image rootfs."""

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

HEAD = "210ca3480a3e138dc34598282c0a9221c08b2851"
SLOTS = (
    "public/observe-forwarder",
    "alerting/alertmanager",
    "standard/blackbox",
    "standard/prometheus",
    "influx/blackbox",
    "influx/prometheus",
)
PM = {
    "apk": ("lib/apk/db/installed", "var/lib/apk/db/installed"),
    "dpkg": ("var/lib/dpkg/status", "var/lib/dpkg/status.d/"),
    "rpm": ("var/lib/rpm/", "usr/lib/sysimage/rpm/"),
    "pacman": ("var/lib/pacman/local/",),
    "opkg": ("usr/lib/opkg/status", "var/lib/opkg/status"),
    "pkg": ("var/db/pkg/",),
    "nix": ("nix/var/nix/db/",),
}
OS_MARKERS = (
    "etc/os-release",
    "usr/lib/os-release",
    "etc/alpine-release",
    "etc/debian_version",
    "etc/fedora-release",
    "etc/redhat-release",
)
ELF_MARKERS = ("bin/busybox", "usr/bin/busybox", "busybox")


def absolute_tar_path(path):
    """Normalize tar path names without executing or extracting anything."""
    node = PurePosixPath(path)
    if ".." in node.parts:
        raise ValueError("UNEXPECTED_ARCHIVE_PATH")
    return str(node).lstrip("/")


def inspect_archive(stream):
    """Return known package-store/OS-marker categories, not path listings."""
    package_paths = set()
    os_markers = set()
    busybox = False
    members = 0
    with tarfile.open(fileobj=stream, mode="r|*") as archive:
        for member in archive:
            members += 1
            if members > 2_000_000:
                raise ValueError("ROOTFS_ENTRY_LIMIT")
            name = absolute_tar_path(member.name)
            if name in OS_MARKERS:
                os_markers.add(name)
            if name in ELF_MARKERS:
                busybox = True
            for manager, patterns in PM.items():
                if any(
                    (name == p[:-1] or name.startswith(p))
                    if p.endswith("/")
                    else name == p
                    for p in patterns
                ):
                    package_paths.add(manager)
    if not members:
        raise ValueError("EMPTY_ROOTFS")
    return {
        "rootfs_entries": members,
        "known_package_store_markers": sorted(package_paths),
        "os_release_marker_count": len(os_markers),
        "busybox_path_detected": busybox,
        "coverage": (
            "known_package_store_marker_found"
            if package_paths
            else "no_known_package_store_marker_in_export"
        ),
    }


def run(slots, docker, timeout):
    """Inspect only allowlisted immutable images; never start a container."""
    results = {}
    for label, image_id in slots:
        actual = docker.check(
            "image",
            "inspect",
            "--format",
            "{{.Id}} {{.Os}}/{{.Architecture}}",
            image_id,
        )
        if actual != image_id + " linux/amd64":
            raise ValueError("MINIMAL_IMAGE_ID_OR_PLATFORM_MISMATCH")
        container = docker.check(
            "create",
            "--pull=never",
            "--network",
            "none",
            "--entrypoint",
            "/bin/false",
            image_id,
        )
        if not re.fullmatch(r"[a-f0-9]{64}", container):
            raise ValueError("INVALID_CREATED_CONTAINER_TOKEN")
        try:
            with docker.export(container, timeout) as stream:
                results[label] = {
                    "image_id": image_id,
                    **inspect_archive(stream),
                }
        finally:
            docker.check("rm", "-fv", container)
    return results


class Docker:
    """Use only the local hosted daemon with no inherited registry auth."""

    def __init__(self, temp):
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": temp,
            "DOCKER_HOST": "unix:///var/run/docker.sock",
            "DOCKER_CONFIG": temp,
            "LANG": "C.UTF-8",
        }

    def check(self, *argv):
        """Capture untrusted command output; never emit command arguments."""
        return subprocess.check_output(
            ["docker", "--context", "default", *argv],
            env=self.env,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=120,
        ).strip()

    def export(self, container, timeout):
        """Return a bounded export stream and check its exit status."""
        from contextlib import contextmanager

        @contextmanager
        def stream():
            # GNU timeout is an outer bound even if archive parsing blocks.
            with subprocess.Popen(
                [
                    "timeout",
                    "--signal=TERM",
                    str(timeout),
                    "docker",
                    "--context",
                    "default",
                    "export",
                    container,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=self.env,
            ) as process:
                try:
                    yield process.stdout
                    # Drain trailing tar padding before waiting on Docker.
                    while process.stdout.read(65536):
                        pass
                    if process.wait(timeout=5):
                        raise ValueError("ROOTFS_EXPORT_FAILED")
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)

        return stream()


def main():
    """Require the exact image scan summary produced on this same runner."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True, type=Path)
    args = parser.parse_args()
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("RUNNER_OS") != "Linux"
        or os.environ.get("RUNNER_ARCH") != "X64"
        or os.environ.get("GITHUB_EVENT_NAME") != "pull_request"
        or os.environ.get("GITHUB_BASE_REF") != "main"
        or os.environ.get("GITHUB_REPOSITORY", "").lower()
        != "hiromura16/lakehouse-foundation-r"
        or os.uname().machine != "x86_64"
    ):
        parser.error("ROOTFS_EVIDENCE_HOSTED_AMD64_ONLY")
    try:
        summary = json.loads(args.summary.read_text())
        if summary["source"] != HEAD or summary["successful_scans"] != 27:
            raise ValueError("EXACT_27_SCAN_REQUIRED")
        slots = []
        for label in SLOTS:
            record = summary["per_slot"][label]
            image_id = summary["id_by_slot"][label]
            if (
                record["os"] is not None
                or record["os_scanned"] is not False
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
            ):
                raise ValueError("EXPECTED_MINIMAL_IMAGE_SCOPE_CHANGED")
            slots.append((label, image_id))
        with tempfile.TemporaryDirectory(prefix="foundation-rootfs-") as temp:
            print(
                json.dumps(
                    {
                        "source": HEAD,
                        "coverage": "Markers only; unmanaged files possible",
                        "minimal_image_rootfs": run(
                            slots, Docker(temp), timeout=120
                        ),
                    }
                )
            )
        return 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ) as error:
        print(f"ROOTFS_EVIDENCE_ERROR={type(error).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
