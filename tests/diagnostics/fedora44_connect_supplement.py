"""Separate vendor-advisory comparison for the exact restored Connect image."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

HEAD = "210ca3480a3e138dc34598282c0a9221c08b2851"
MIRROR = (
    "https://dl.fedoraproject.org/pub/fedora/linux/updates/44/"
    "Everything/x86_64/"
)
METALINK = (
    "https://mirrors.fedoraproject.org/metalink?"
    "repo=updates-released-f44&arch=x86_64"
)
REF = "foundation-r-cdc-stage3-connect:archive"
HEX = re.compile("[a-f0-9]{64}")
EVR = re.compile(r"[A-Za-z0-9_.+~^-]+")
CVE = re.compile(r"CVE-\d{4}-\d{4,}")


def sha(data):
    """Return the lowercase SHA-256 of metadata bytes."""
    return hashlib.sha256(data).hexdigest()


class FedoraRedirect(urllib.request.HTTPRedirectHandler):
    """Allow redirects only on the fixed public Fedora hostname."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        original = urllib.parse.urlsplit(req.full_url)
        trial = urllib.parse.urlsplit(newurl)
        if trial.scheme != "https" or trial.netloc != original.netloc:
            raise ValueError("UNEXPECTED_METADATA_REDIRECT")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, limit):
    """Fetch only the fixed Fedora release metadata scope and drop proxies."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), FedoraRedirect()
    )
    with opener.open(url, timeout=20) as stream:
        if not stream.url.startswith("https://"):
            raise ValueError("TLS_REQUIRED")
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("METADATA_READ_LIMIT")
    return payload


def vendor_metadata(run):
    """Accept only current official stable repomd and its updateinfo bytes."""
    metal_root = ET.fromstring(request(METALINK, 1024**2))
    metadata_file = metal_root.find(".//{*}file[@name='repomd.xml']")
    if metadata_file is None:
        raise ValueError("MISSING_REPOMD")
    official = metadata_file.find("./{*}verification/{*}hash[@type='sha256']")
    if official is None or not HEX.fullmatch(official.text or ""):
        raise ValueError("CURRENT_METADATA_CHECKSUM_REQUIRED")
    repomd = request(MIRROR + "repodata/repomd.xml", 1024**2)
    if sha(repomd) != official.text:
        raise ValueError("FEDORA_REPOMD_NOT_CURRENT")
    root = ET.fromstring(repomd)
    item = root.find("./{*}data[@type='updateinfo']")
    if item is None:
        raise ValueError("UPDATEINFO_MISSING")
    href = item.find("./{*}location").attrib["href"]
    if not re.fullmatch(r"repodata/[a-f0-9]{64}-updateinfo\.xml\.zst", href):
        raise ValueError("UNEXPECTED_UPDATEINFO_PATH")
    checksum = item.findtext("./{*}checksum[@type='sha256']")
    open_checksum = item.findtext("./{*}open-checksum[@type='sha256']")
    compressed_size = int(item.findtext("./{*}size"))
    open_size = int(item.findtext("./{*}open-size"))
    if not (
        0 < compressed_size <= 32 * 1024**2 and 0 < open_size <= 128 * 1024**2
    ):
        raise ValueError("UPDATEINFO_SIZE_LIMIT")
    payload = request(MIRROR + href, compressed_size)
    if len(payload) != compressed_size or sha(payload) != checksum:
        raise ValueError("UPDATEINFO_COMPRESSED_MISMATCH")
    raw = run(["zstd", "-dcq", "--memory=128MB"], payload)
    if len(raw) != open_size or sha(raw) != open_checksum:
        raise ValueError("UPDATEINFO_CONTENT_MISMATCH")
    report = {
        "fedora_version": 44,
        "fedora_repository": "updates-released-f44",
        "metadata_updated_utc": datetime.fromtimestamp(
            int(item.findtext("./{*}timestamp")), UTC
        ).isoformat(),
        "repomd_sha256": sha(repomd),
        "updateinfo_sha256": sha(payload),
    }
    return ET.fromstring(raw), report


def parse_rpms(raw):
    """Keep installed Fedora name/arch/EVR exact; separate non-Fedora rows."""
    packages = {}
    excluded = 0
    for row in raw.splitlines():
        name, epoch, version, release, arch, vendor = row.split("\t")
        if vendor != "Fedora Project":
            excluded += 1
            continue
        if not all(
            EVR.fullmatch(val) for val in (name, version, release, arch)
        ):
            raise ValueError("UNEXPECTED_RPM_FIELD")
        key = (name, arch)
        if key in packages:
            raise ValueError("AMBIGUOUS_INSTALLED_RPM")
        packages[key] = (int(epoch), version, release)
    if not packages:
        raise ValueError("FEDORA_RPM_INVENTORY_EMPTY")
    return packages, excluded


def advisories_for_installed(root, packages):
    """Match official stable security advisories by exact name/arch."""
    records = []
    for update in root.findall("./update"):
        severity = update.findtext("./severity")
        if (
            update.get("status") != "stable"
            or update.get("type") != "security"
            or update.findtext("./release") != "Fedora 44"
            or severity not in ("Critical", "Important")
        ):
            continue
        update_id = update.findtext("./id")
        if not update_id:
            raise ValueError("FEDORA_ADVISORY_ID_MISSING")
        cves = frozenset(
            item.get("id")
            for item in update.findall("./references/reference")
            if item.get("type") == "cve" and CVE.fullmatch(item.get("id", ""))
        )
        for package in update.findall("./pkglist/collection/package"):
            key = (package.get("name"), package.get("arch"))
            if key not in packages:
                continue
            version, release = (
                package.get("version", ""),
                package.get("release", ""),
            )
            if not EVR.fullmatch(version) or not EVR.fullmatch(release):
                raise ValueError("UNEXPECTED_ADVISORY_EVR")
            fix = (int(package.get("epoch") or "0"), version, release)
            records.append((key, fix, severity, update_id, cves))
    if not records:
        raise ValueError("NO_MATCHING_FEDORA_ADVISORIES")
    return records


def rpm_less_many(rpm, comparisons):
    """Feed only validated EVRs into RPM's native comparator, offline."""
    result = []
    for index in range(0, len(comparisons), 100):
        end = index + 100
        chunk = comparisons[index:end]
        args = ["--eval"]
        program = "%{lua:"
        for old, new in chunk:
            if old[0] != new[0]:
                program += f'print("{int(old[0] < new[0])} ");'
                continue
            if not all(EVR.fullmatch(value) for value in (*old[1:], *new[1:])):
                raise ValueError("UNEXPECTED_COMPARISON_EVR")
            program += (
                f'local v=rpm.vercmp("{old[1]}", "{new[1]}");'
                f'if v==0 then v=rpm.vercmp("{old[2]}", "{new[2]}") end;'
                'print(v < 0 and "1 " or "0 ");'
            )
        args.append(program + "}")
        rows = rpm(*args).split()
        if len(rows) != len(chunk) or any(
            row not in ("0", "1") for row in rows
        ):
            raise ValueError("RPM_NATIVE_COMPARISON_FAILED")
        result += [row == "1" for row in rows]
    return result


def result_counts(records, affected):
    """Print only scope and aggregate counts, not RPMs/advisory details."""
    out = {}
    for severity in ("Critical", "Important"):
        matches = [record for record in records if record[2] == severity]
        hits = [
            record
            for record, applies in zip(records, affected, strict=True)
            if applies and record[2] == severity
        ]
        out[severity] = {
            "installed_name_arch_pairs_matched": len(
                {record[0] for record in matches}
            ),
            "stable_advisories_matched": len(
                {record[3] for record in matches}
            ),
            "name_arch_pairs_with_vendor_update": len(
                {record[0] for record in hits}
            ),
            "vendor_advisories_with_update": len(
                {record[3] for record in hits}
            ),
            "unique_cves_with_vendor_update": len(
                {cve for record in hits for cve in record[4]}
            ),
        }
    return out


def main():
    """Run only on the same hosted runner that restored and scanned Connect."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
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
        or not args.summary
    ):
        parser.error("FEDORA_SUPPLEMENT_HOSTED_AMD64_ONLY")
    stage = "source"
    try:
        with tempfile.TemporaryDirectory(
            prefix="foundation-fedora44-"
        ) as temporary:
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": temporary,
                "TMPDIR": temporary,
                "LANG": "C.UTF-8",
                "DOCKER_HOST": "unix:///var/run/docker.sock",
                "DOCKER_CONFIG": temporary,
            }

            def run(argv, payload=None):
                return subprocess.check_output(
                    argv,
                    cwd=args.source,
                    env=env,
                    timeout=120,
                    input=payload,
                    stderr=subprocess.DEVNULL,
                )

            if run(["git", "rev-parse", "HEAD"]).decode().strip() != HEAD:
                raise ValueError("EXACT_SOURCE_REQUIRED")
            stage = "fedoraproject-stable-updateinfo"
            root, report = vendor_metadata(run)
            if args.prepare_only:
                print(json.dumps({**report, "mode": "metadata-only"}))
                return 0
            stage = "exact-image-id"
            summary = json.loads(args.summary.read_text())
            image_id = summary["id_by_slot"]["cdc/connect"]
            if (
                summary["source"] != HEAD
                or summary["per_slot"]["cdc/connect"]["os"] != "fedora"
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
            ):
                raise ValueError("REVIEWED_CONNECT_SUMMARY_REQUIRED")
            actual = (
                run(
                    [
                        "docker",
                        "--context",
                        "default",
                        "image",
                        "inspect",
                        "--format",
                        "{{.Id}} {{.Os}}/{{.Architecture}}",
                        REF,
                    ]
                )
                .decode()
                .strip()
            )
            if actual != image_id + " linux/amd64":
                raise ValueError("RESTORED_CONNECT_ID_MISMATCH")
            stage = "read-installed-rpm"

            def rpm(*argv):
                return run(
                    [
                        "docker",
                        "--context",
                        "default",
                        "run",
                        "--rm",
                        "--pull",
                        "never",
                        "--network",
                        "none",
                        "--read-only",
                        "--cap-drop",
                        "ALL",
                        "--security-opt",
                        "no-new-privileges:true",
                        "--pids-limit",
                        "64",
                        "--memory",
                        "256m",
                        "--entrypoint",
                        "rpm",
                        image_id,
                        *argv,
                    ]
                ).decode()

            stage = "verify-fedora-44-release-rpm"
            installed_release = rpm(
                "-q",
                "--qf",
                "%{NAME}\t%{VERSION}\t%{ARCH}\t%{VENDOR}\n",
                "fedora-release-common",
            ).splitlines()
            if installed_release != [
                "fedora-release-common\t44\tnoarch\tFedora Project"
            ]:
                raise ValueError("FEDORA_MAJOR_VERSION_MISMATCH")
            stage = "read-installed-rpm"
            packages, excluded = parse_rpms(
                rpm(
                    "-qa",
                    "--qf",
                    "%{NAME}\t%{EPOCHNUM}\t%{VERSION}\t%{RELEASE}"
                    "\t%{ARCH}\t%{VENDOR}\n",
                )
            )
            stage = "compare-fedora-vendor-security-advisories"
            records = advisories_for_installed(root, packages)
            affected = rpm_less_many(
                rpm, [(packages[key], fix) for key, fix, *_ in records]
            )
            print(
                json.dumps(
                    {
                        **report,
                        "image_id": image_id,
                        "installed_fedora_rpms": len(packages),
                        "excluded_non_fedora_package_rows": excluded,
                        "coverage": (
                            "Fedora 44 stable; exact name and arch; "
                            "Important/Critical only"
                        ),
                        "not_covered": [
                            "No-fix/unpublished or absent from snapshot",
                            "Advisories below Important and non-Fedora RPMs",
                            "Non-RPM, JVM or application reachability",
                        ],
                        "counts": result_counts(records, affected),
                    }
                )
            )
            return int(any(affected))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
        ET.ParseError,
    ) as err:
        print(
            f"FEDORA_SUPPLEMENT_FAILED_STAGE={stage} "
            f"TYPE={type(err).__name__}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
