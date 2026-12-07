"""Compare reviewed RPM provenance to the actual immutable build inputs.

This is deliberately not a Fedora freshness or full-image coverage decision.
"""

import hashlib
import json
import re
from pathlib import Path

from tests.integration.sqlserver import cdc_gate_diagnostics as diagnostic

BASE = Path(__file__).resolve().parents[3] / "infra/cdc-infrastructure"
HEX = r"[a-f0-9]{64}"
EVR = r"[A-Za-z0-9_.+~^-]+"
ID = r"FEDORA-[0-9]{4}-[a-f0-9]{10}"
CVE = r"CVE-[0-9]{4}-[0-9]{4,}"
ADD = re.compile(
    rf"ADD --checksum=sha256:({HEX}) "
    rf"https://kojipkgs\.fedoraproject\.org/packages/({EVR})/({EVR})/({EVR})"
    rf"/data/signed/([a-f0-9]{{8}})/x86_64/({EVR})\.x86_64\.rpm /rpms/"
)


def require(ok, code="FEDORA_LOCK_SCHEMA"):
    """Never put provenance data into exception messages."""
    if not ok:
        raise ValueError(code)


def schema(row, fields):
    """Require exact object fields."""
    require(type(row) is dict and set(row) == set(fields.split()))


def matches(pattern, value):
    """Reject non-string fields, not merely unmatchable text."""
    return type(value) is str and re.fullmatch(pattern, value) is not None


def unique_object(pairs):
    """Do not accept duplicate JSON object keys."""
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def version_release(row):
    """Reconstruct the original vendor version and release byte-for-byte."""
    values = []
    for field in ("version", "release"):
        parts = row[field]
        require(
            type(parts) is list
            and 0 < len(parts) <= 32
            and all(matches(r"[A-Za-z0-9_+~^]+", part) for part in parts)
        )
        values.append(".".join(parts))
    return "-".join(values)


def public_pin(script, assignment, pattern):
    """Read one exact public hex literal, without evaluating shell syntax."""
    values = re.findall(rf"^\s*{assignment}=(.*)$", script, re.M)
    require(
        len(values) == 1 and matches(pattern, values[0]),
        "FEDORA_LOCK_SIGNING_KEY",
    )
    return values[0]


def verify(base=BASE):
    """Validate manifests and signer pins without the network or Docker."""
    with diagnostic.scope("fedora-lock-parse", "connect"):
        lock = json.loads(
            (base / "fedora-reviewed-rpms.json").read_text(encoding="ascii"),
            object_pairs_hook=unique_object,
        )
        schema(
            lock,
            "schema fedora_version expected_rpm_count public_signer "
            "advisories rpms",
        )
        require(lock["schema"] == "cdc-fedora-reviewed-rpms-v3")
        require(
            type(lock["fedora_version"]) is int
            and lock["fedora_version"] == 44
        )
        count = lock["expected_rpm_count"]
        require(
            type(count) is int
            and 0 < count <= 64
            and type(lock["rpms"]) is list
            and len(lock["rpms"]) == count,
            "FEDORA_LOCK_COUNT",
        )
        public = lock["public_signer"]
        schema(
            public,
            "source fingerprint_assignment key_file_sha256_assignment "
            "verifier_digest",
        )
        require(
            public["source"] == "verify-fedora-rpms.sh"
            and public["fingerprint_assignment"] == "fingerprint"
            and public["key_file_sha256_assignment"] == "sha"
            and matches(HEX, public["verifier_digest"]),
            "FEDORA_LOCK_SIGNING_KEY",
        )
        verifier = (base / "verify-fedora-rpms.sh").read_bytes()
        require(
            hashlib.sha256(verifier).hexdigest() == public["verifier_digest"],
            "FEDORA_LOCK_SIGNING_KEY",
        )
        script = verifier.decode("utf-8")
        signer = public_pin(script, "fingerprint", r"[a-f0-9]{40}")
        public_pin(script, "sha", HEX)
        advisory = {}
        require(type(lock["advisories"]) is list and bool(lock["advisories"]))
        for entry in lock["advisories"]:
            schema(entry, "id source cves reference")
            source = entry["source"]
            schema(source, "name version release")
            key, cves = entry["id"], entry["cves"]
            require(
                matches(ID, key)
                and key not in advisory
                and matches(EVR, source["name"])
                and entry["reference"]
                == "https://bodhi.fedoraproject.org/updates/" + key
                and type(cves) is list
                and all(matches(CVE, cve) for cve in cves)
                and cves == sorted(set(cves))
            )
            advisory[key] = f"{source['name']}-{version_release(source)}"

        expected_rows, expected_sources, used_advisories = [], set(), set()
        names = set()
        for rpm in lock["rpms"]:
            schema(
                rpm,
                "name epoch previous fixed arch sha256 advisory_id",
            )
            name, epoch = rpm["name"], rpm["epoch"]
            for field in ("previous", "fixed"):
                schema(rpm[field], "version release")
            old, fixed = (
                version_release(rpm[k]) for k in ("previous", "fixed")
            )
            key = rpm["advisory_id"]
            require(
                all(matches(EVR, field) for field in (name, old, fixed))
                and name not in names
                and type(epoch) is int
                and 0 <= epoch <= 65535
                and rpm["arch"] == "x86_64"
                and matches(HEX, rpm["sha256"])
                and matches(ID, key)
                and key in advisory
            )
            names.add(name)
            used_advisories.add(key)
            expected_rows.append(f"{name}|{epoch}|{old}|{fixed}")
            expected_sources.add(
                (rpm["sha256"], advisory[key], f"{name}-{fixed}")
            )
        require(used_advisories == set(advisory))

        versions = (
            (base / "fedora-rpms.lock")
            .read_text(encoding="ascii")
            .splitlines()
        )
        dockerfile = (base / "connect.Dockerfile").read_text(encoding="utf-8")
        lines = [
            line for line in dockerfile.splitlines() if line.startswith("ADD ")
        ]
        require(len(versions) == len(lines) == count, "FEDORA_LOCK_COUNT")
        require(versions == expected_rows, "FEDORA_LOCK_RPM_BINDING")
        sources = set()
        for line in lines:
            match = ADD.fullmatch(line)
            require(match is not None, "FEDORA_LOCK_RPM_BINDING")
            checksum, package, version, release, key_id, filename = (
                match.groups()
            )
            require(key_id == signer[-8:], "FEDORA_LOCK_SIGNING_KEY")
            sources.add((checksum, f"{package}-{version}-{release}", filename))
        require(sources == expected_sources, "FEDORA_LOCK_RPM_BINDING")
        return {"rpm_count": count, "advisory_count": len(advisory)}
