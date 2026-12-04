#!/usr/bin/env python3
"""固定したローカル実行イメージだけをTrivyで検査し、判定証跡を残す。"""

import argparse
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.76.2"
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
DB_KEYS = ("VulnerabilityDB", "JavaDB")


def image_ids(manifest, expected):
    """行ごとのイメージIDを検証し、タグ・重複・件数違いを拒否する。"""
    values = manifest.read_text(encoding="ascii").splitlines()
    if (
        len(values) != expected
        or len(set(values)) != expected
        or not all(IMAGE_ID.fullmatch(value) for value in values)
    ):
        raise ValueError("IMAGE_MANIFEST_INVALID")
    return values


def scan_report(payload, expected):
    """OS未評価を空の脆弱性一覧と区別して集計する。"""
    metadata = payload["Metadata"]
    if metadata["ImageID"] != expected:
        raise ValueError("IMAGE_ID_CHANGED")
    results = payload["Results"]
    os_family = (metadata.get("OS") or {}).get("Family")
    os_scanned = bool(os_family) and any(
        result.get("Class") == "os-pkgs"
        and result.get("Type") == os_family
        and result.get("Packages")
        for result in results
    )
    counts = {}
    for result in results:
        package_type = result["Type"]
        bucket = counts.setdefault(
            package_type,
            {
                severity: {"fix_available": 0, "no_fix_listed": 0}
                for severity in ("CRITICAL", "HIGH")
            },
        )
        for vuln in result.get("Vulnerabilities") or ():
            severity = vuln["Severity"]
            if severity not in bucket:
                raise ValueError("IMAGE_SCAN_SEVERITY_UNEXPECTED")
            column = (
                "fix_available"
                if vuln.get("FixedVersion")
                else "no_fix_listed"
            )
            bucket[severity][column] += 1
    return {"os": os_family, "os_scanned": os_scanned, "counts": counts}


def tool_runner(binary, output):
    """既存の除外設定や別のDocker接続先を使わず、保護された場所で実行する。"""
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("TRIVY_", "DOCKER_"))
    }
    empty = output / "no-exclusions.yaml"
    empty.write_text("{}\n", encoding="ascii")
    config = output / "trivy-config.yaml"
    config.write_text("{}\n", encoding="ascii")

    def run(*args, timeout=900):
        return subprocess.run(
            [binary, "--config", str(config), *args],
            cwd=output,
            env=clean_env,
            capture_output=True,
            check=True,
            timeout=timeout,
        ).stdout

    return run


def examine(ids, run, output):
    """同じDB版で全イメージを検査し、個別失敗も台帳に残す。"""
    version = json.loads(run("--version", "--format", "json"))
    if version["Version"] != VERSION:
        raise ValueError("TRIVY_VERSION_MISMATCH")
    cache = str(output / "cache")
    options = ("--cache-dir", cache, "--no-progress")
    run("image", *options, "--download-db-only")
    run("image", *options, "--download-java-db-only")
    metadata = json.loads(
        run("--cache-dir", cache, "--version", "--format", "json")
    )
    if any(not metadata.get(key, {}).get("UpdatedAt") for key in DB_KEYS):
        raise ValueError("TRIVY_DB_TIMESTAMP_MISSING")
    records = []
    for index, image_id in enumerate(ids, start=1):
        target = output / f"image-{index:02d}.json"
        try:
            payload = run(
                "image",
                *options,
                "--skip-db-update",
                "--skip-java-db-update",
                "--skip-version-check",
                "--cache-backend",
                "memory",
                "--image-src",
                "docker",
                "--scanners",
                "vuln",
                "--pkg-types",
                "os,library",
                "--severity",
                "HIGH,CRITICAL",
                "--list-all-pkgs",
                "--ignorefile",
                str(output / "no-exclusions.yaml"),
                "--format",
                "json",
                image_id,
            )
            target.write_bytes(payload)
            record = scan_report(json.loads(payload), image_id)
        except (
            subprocess.TimeoutExpired,
            subprocess.CalledProcessError,
            KeyError,
            ValueError,
            TypeError,
        ) as exc:
            records.append({"image_id": image_id, "error": type(exc).__name__})
        else:
            records.append(
                {"image_id": image_id, "file": target.name, **record}
            )
    return metadata, records


def main():
    """検査漏れ・OS未評価・修正版ありの重大検出を合格扱いにしない。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trivy", default="trivy")
    parser.add_argument("--expected-count", type=int, default=27)
    args = parser.parse_args()
    binary = shutil.which(args.trivy)
    if not binary or args.expected_count < 1:
        parser.error("TRIVY_BINARY_OR_COUNT_INVALID")
    try:
        ids = image_ids(args.manifest, args.expected_count)
        os.umask(0o077)
        output = args.output.resolve()
        output.mkdir(mode=0o700)
        run = tool_runner(str(Path(binary).resolve()), output)
        databases, records = examine(ids, run, output)
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"IMAGE_SCAN_SETUP_FAILED: {type(exc).__name__}\n")

    failed = [
        item["image_id"] for item in records if not item.get("os_scanned")
    ]
    fixable = sum(
        group["CRITICAL"]["fix_available"]
        for item in records
        for group in item.get("counts", {}).values()
    )
    summary = {
        "recorded_utc": datetime.now(timezone.utc).isoformat(),
        "trivy": databases,
        "expected_count": args.expected_count,
        "results": records,
        "incomplete_or_os_not_scanned": failed,
        "fixable_critical_occurrences": fixable,
    }
    (output / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    print(f"IMAGE_SCAN_COUNT={len(records)}")
    print(f"IMAGE_SCAN_INCOMPLETE={len(failed)}")
    print(f"IMAGE_SCAN_CRITICAL_FIXABLE={fixable}")
    return int(bool(failed or fixable))


if __name__ == "__main__":
    raise SystemExit(main())
