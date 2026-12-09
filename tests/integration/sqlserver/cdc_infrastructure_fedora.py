"""Separate vendor-advisory comparison for the exact restored Connect image."""

import hashlib
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

from tests.integration.sqlserver import cdc_gate_diagnostics as diagnostic

MIRROR = (
    "https://dl.fedoraproject.org/pub/fedora/linux/updates/44/"
    "Everything/x86_64/"
)
FALLBACK_MIRROR = (
    "https://ftp.yz.yamagata-u.ac.jp/pub/linux/fedora-projects/"
    "fedora/linux/updates/44/Everything/x86_64/"
)
REPOMD_PATH = "repodata/repomd.xml"
METALINK = (
    "https://mirrors.fedoraproject.org/metalink?"
    "repo=updates-released-f44&arch=x86_64"
)
HEX = re.compile("[a-f0-9]{64}")
EVR = re.compile(r"[A-Za-z0-9_.+~^-]+")
CVE = re.compile(r"CVE-\d{4}-\d{4,}")


def sha(data):
    """Return the lowercase SHA-256 of metadata bytes."""
    return hashlib.sha256(data).hexdigest()


class FedoraRedirect(urllib.request.HTTPRedirectHandler):
    """Allow only same-origin HTTPS redirects on the fixed delivery hosts."""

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


def current_repomd(metadata_file, expected):
    """Choose only the primary Metalink SHA, never a stale alternate."""
    base = MIRROR
    repomd = request(base + REPOMD_PATH, 1024**2)
    if sha(repomd) == expected:
        return base, repomd
    fallback = FALLBACK_MIRROR + REPOMD_PATH
    if any(
        url.text == fallback and url.get("protocol") == "https"
        for url in metadata_file.findall("./{*}resources/{*}url")
    ):
        repomd = request(fallback, 1024**2)
        if sha(repomd) == expected:
            return FALLBACK_MIRROR, repomd
    raise ValueError("FEDORA_REPOMD_NOT_CURRENT")


def vendor_metadata(run):
    """Accept only current official stable repomd and its updateinfo bytes."""
    metal_root = ET.fromstring(request(METALINK, 1024**2))
    metadata_file = metal_root.find(".//{*}file[@name='repomd.xml']")
    if metadata_file is None:
        raise ValueError("MISSING_REPOMD")
    official = metadata_file.find("./{*}verification/{*}hash[@type='sha256']")
    if official is None or not HEX.fullmatch(official.text or ""):
        raise ValueError("CURRENT_METADATA_CHECKSUM_REQUIRED")
    mirror, repomd = current_repomd(metadata_file, official.text)
    root = ET.fromstring(repomd)
    items = root.findall("./{*}data[@type='updateinfo']")
    if len(items) != 1:
        raise ValueError("UPDATEINFO_MISSING")
    item = items[0]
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
    payload = request(mirror + href, compressed_size)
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
    body = ET.fromstring(raw)
    if body.tag != "updates":
        raise ValueError("UPDATEINFO_XML_ROOT")
    return body, report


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
    covered = set()
    for update in root.findall("./update"):
        kind = update.get("type")
        if kind not in {
            "bugfix",
            "enhancement",
            "newpackage",
            "security",
            "unspecified",
        }:
            raise ValueError("FEDORA_ADVISORY_TYPE")
        if kind != "security":
            continue
        severity = update.findtext("./severity")
        if (
            update.get("status") != "stable"
            or update.findtext("./release") != "Fedora 44"
            or severity
            not in {"Critical", "Important", "Moderate", "Low", "None"}
        ):
            raise ValueError("FEDORA_ADVISORY_SCOPE")
        if severity not in ("Critical", "Important"):
            continue
        covered.add(severity)
        update_id = update.findtext("./id")
        if not update_id:
            raise ValueError("FEDORA_ADVISORY_ID_MISSING")
        cves = frozenset(
            item.get("id")
            for item in update.findall("./references/reference")
            if item.get("type") == "cve" and CVE.fullmatch(item.get("id", ""))
        )
        payload = update.findall("./pkglist/collection/package")
        if not payload:
            raise ValueError("FEDORA_ADVISORY_PACKAGES_MISSING")
        for package in payload:
            key = (package.get("name"), package.get("arch"))
            if not all(v and EVR.fullmatch(v) for v in key):
                raise ValueError("FEDORA_ADVISORY_PACKAGE_KEY")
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
    if not records or covered != {"Critical", "Important"}:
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


def applicable_updates(records, affected, packages):
    """公開イメージに当てはまる公式更新を、診断用の項目だけに絞る。"""
    return sorted(
        {
            (update_id, severity, *key, packages[key], fix)
            for (key, fix, severity, update_id, _), applies in zip(
                records, affected, strict=True
            )
            if applies
            and re.fullmatch(r"FEDORA-[0-9]{4}-[0-9a-f]+", update_id)
        }
    )


def rpm_inventory(run, image_id):
    """Read the exact hosted AMD64 Connect image's Fedora RPM inventory."""
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
        raise ValueError("FEDORA_IMAGE_ID_INVALID")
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
                image_id,
            ]
        )
        .decode()
        .strip()
    )
    if actual != image_id + " linux/amd64":
        raise ValueError("FEDORA_IMAGE_ID_MISMATCH")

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
    packages, excluded = parse_rpms(
        rpm(
            "-qa",
            "--qf",
            "%{NAME}\t%{EPOCHNUM}\t%{VERSION}\t%{RELEASE}"
            "\t%{ARCH}\t%{VENDOR}\n",
        )
    )
    return rpm, packages, excluded


def examine(run, image_id):
    """Compare verified inventory with official Fedora security advisories."""
    with diagnostic.scope("fedora-rpm-verify", "connect"):
        rpm, packages, excluded = rpm_inventory(run, image_id)
    root, report = vendor_metadata(run)
    records = advisories_for_installed(root, packages)
    affected = rpm_less_many(
        rpm, [(packages[key], fix) for key, fix, *_ in records]
    )
    return {
        **report,
        "image_id": image_id,
        "installed_fedora_rpms": len(packages),
        "excluded_non_fedora_package_rows": excluded,
        "coverage": (
            "Fedora 44 stable, same name/architecture, Critical/Important"
        ),
        "not_covered": [
            "No-fix/unpublished or absent from snapshot",
            "Advisories below Important and non-Fedora RPMs",
            "Non-RPM, JVM or application reachability",
        ],
        "applicable_updates": applicable_updates(records, affected, packages),
        "counts": result_counts(records, affected),
    }
