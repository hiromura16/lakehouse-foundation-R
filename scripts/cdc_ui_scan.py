"""Kafbat UIと入口それぞれの固定イメージ・例外・検査範囲を照合する。"""

from datetime import UTC, datetime, timedelta

IMAGE = (
    "ghcr.io/kafbat/kafka-ui:v1.5.1@sha256:"
    "c27b26c5f42cb3c9dca61c0f05dbd7cde1854b0f82f0c7536f2946f753d72063"
)
CONFIG = (
    "sha256:cfa41d562775ac133c5f2b55683bdc73f6075435cf67c39013552b42dbe0cf1b"
)
INGRESS_MANIFEST = (
    "sha256:0616b208d25086f7a903e993626c56193787307fec4423bf7d3ce77194d2b1c5"
)
INGRESS_CONFIG = (
    "sha256:0f08911480c0dd1430bf13985cd24b372c3d7e4a5e2e81856e8cfdc6f420a60f"
)
INGRESS_IMAGE = "docker.io/library/nginx:stable-alpine@" + INGRESS_MANIFEST
INGRESS_SCAN_REF = "docker.io/library/nginx@" + INGRESS_MANIFEST
INGRESS_REFS = frozenset({INGRESS_SCAN_REF, "nginx@" + INGRESS_MANIFEST})
# Alpine Secdbが修正版を示した行だけ。固定入口のUNKNOWN限定で使用する。
INGRESS_UNKNOWN_ROWS = {
    ("CVE-2026-140044", "busybox"): ("1.37.0-r31", "1.37.0-r32"),
    ("CVE-2026-140044", "busybox-binsh"): ("1.37.0-r31", "1.37.0-r32"),
    ("CVE-2026-140044", "ssl_client"): ("1.37.0-r31", "1.37.0-r32"),
    ("CVE-2026-120666", "libcrypto3"): ("3.5.9-r1", "3.5.10-r0"),
    ("CVE-2026-120666", "libssl3"): ("3.5.9-r1", "3.5.10-r0"),
}
INDEX = (
    "sha256:c0585fdfed6a9b8adedc3b0965113d4a84f292d61e58a2c7dcc603394defb7d1"
)
IDS = frozenset({"CVE-2026-47890", "CVE-2026-47892"})
PACKAGE = "org.springframework:spring-webflux"
VERSION = "6.2.19"
SEVERITIES = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


class ScanRejected(ValueError):
    """既知の限定例外に収まらない、または根拠が足りない。"""


def require(condition):
    """不明な状態を安全と推定しない。"""
    if not condition:
        raise ScanRejected("CDC UIのスキャン証跡が適用条件を満たしません。")


def validate_scan(record, report, *, now=None):
    """SHA・対象範囲・鮮度を確認し、限定外の重大検出を拒否する。"""
    require(
        record["image"] == IMAGE
        and record["index"] == INDEX
        and record["config"] == CONFIG
        and record["platform"] == "linux/amd64"
        and record["approval"] == "isolated-poc-exception"
        and record["excepted_cves"] == sorted(IDS)
    )
    reference = "ghcr.io/kafbat/kafka-ui@" + IMAGE.split("@", 1)[1]
    metadata = report["Metadata"]
    require(
        report["SchemaVersion"] == 2
        and report["Trivy"]["Version"] == "0.76.2"
        and report["ArtifactType"] == "container_image"
        and report["ArtifactName"] == reference
        and reference in metadata["RepoDigests"]
        and metadata["ImageID"] == CONFIG
        and metadata["ImageConfig"]["os"] == "linux"
        and metadata["ImageConfig"]["architecture"] == "amd64"
        and metadata["OS"]["Family"] == "alpine"
        and metadata["OS"]["Name"] == "3.23.8"
        and metadata["OS"].get("EOSL", False) is False
    )
    created = datetime.fromisoformat(report["CreatedAt"])
    now = now or datetime.now(UTC)
    require(
        created.tzinfo is not None
        and now - timedelta(hours=24) <= created <= now
    )
    expected = {("os-pkgs", "alpine"), ("lang-pkgs", "jar")}
    seen = set()
    accepted = set()
    for result in report["Results"]:
        scope = (result["Class"], result["Type"])
        require(scope in expected and scope not in seen)
        seen.add(scope)
        packages = result["Packages"]
        require(
            isinstance(packages, list)
            and bool(packages)
            and all(
                isinstance(p, dict)
                and isinstance(p.get("Name"), str)
                and bool(p["Name"].strip())
                and isinstance(p.get("Version"), str)
                and bool(p["Version"].strip())
                for p in packages
            )
        )
        if scope == ("lang-pkgs", "jar"):
            require(
                any(
                    p["Name"] == PACKAGE and p["Version"] == VERSION
                    for p in packages
                )
            )
        findings = result.get("Vulnerabilities", [])
        require(isinstance(findings, list))
        for finding in findings:
            severity = finding["Severity"]
            cve = finding["VulnerabilityID"]
            require(severity in SEVERITIES)
            if severity == "CRITICAL" or cve in IDS:
                require(
                    scope == ("lang-pkgs", "jar")
                    and severity == "CRITICAL"
                    and finding["PkgName"] == PACKAGE
                    and finding["InstalledVersion"] == VERSION
                    and finding["FixedVersion"] == "7.0.9"
                    and cve in IDS
                    and cve not in accepted
                )
                accepted.add(cve)
    require(seen == expected and accepted == IDS)


def validate_ingress_scan(report, *, now=None):
    """固定NginxのOS証跡を照合し、CRITICALと指定外UNKNOWNを拒否する。"""
    meta = report["Metadata"]
    results = report["Results"]
    created = datetime.fromisoformat(report["CreatedAt"])
    now = now or datetime.now(UTC)
    require(
        report["SchemaVersion"] == 2
        and report["Trivy"]["Version"] == "0.76.2"
        and report["ArtifactType"] == "container_image"
        and report["ArtifactName"] in INGRESS_REFS
        and bool(INGRESS_REFS.intersection(meta["RepoDigests"]))
        and meta["ImageID"] == INGRESS_CONFIG
        and meta["ImageConfig"]["os"] == "linux"
        and meta["ImageConfig"]["architecture"] == "amd64"
        and meta["OS"]["Family"] == "alpine"
        and meta["OS"]["Name"] == "3.24.4"
        and meta["OS"].get("EOSL", False) is False
        and created.tzinfo is not None
        and now - timedelta(hours=24) <= created <= now
        and isinstance(results, list)
        and len(results) == 1
    )
    (result,) = results
    packages = result["Packages"]
    require(
        (result["Class"], result["Type"]) == ("os-pkgs", "alpine")
        and isinstance(packages, list)
        and bool(packages)
        and all(
            isinstance(pkg, dict)
            and isinstance(pkg.get("Name"), str)
            and bool(pkg["Name"].strip())
            and isinstance(pkg.get("Version"), str)
            and bool(pkg["Version"].strip())
            for pkg in packages
        )
        and any(pkg["Name"] == "nginx" for pkg in packages)
        and result.get("ExperimentalModifiedFindings", []) == []
    )
    inventory = {(pkg["Name"], pkg["Version"]) for pkg in packages}
    findings = result.get("Vulnerabilities", [])
    require(isinstance(findings, list))
    accepted = set()
    for finding in findings:
        require(isinstance(finding, dict))
        severity = finding.get("Severity")
        cve = finding.get("VulnerabilityID")
        require(isinstance(cve, str) and bool(cve.strip()))
        if severity in ("LOW", "MEDIUM", "HIGH"):
            continue
        require(severity == "UNKNOWN")
        package = finding.get("PkgName")
        require(isinstance(package, str))
        row = (cve, package)
        installed = finding.get("InstalledVersion")
        fixed = finding.get("FixedVersion")
        source = finding.get("DataSource")
        require(
            row not in accepted
            and INGRESS_UNKNOWN_ROWS.get(row) == (installed, fixed)
            and (package, installed) in inventory
            and finding.get("Status") == "fixed"
            and isinstance(source, dict)
            and source.get("ID") == "alpine"
            and source.get("Name") == "Alpine Secdb"
        )
        accepted.add(row)
