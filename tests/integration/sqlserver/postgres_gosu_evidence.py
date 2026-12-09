"""Validate final merged-filesystem scan evidence for the PG gosu fixture."""

import runpy

from tests.integration.sqlserver import cdc_poc_runtime_images as runtime

GOSU_TARGET = "usr/local/bin/gosu"
GO_STDLIB_VERSION = "v1.27.4"


def require_postgres_gosu_report(payload, actual_manifest):
    """Require bound OS and patched gosu evidence without the #90 exception."""
    runtime.required(
        runtime.gate.digest(actual_manifest), "PG_GOSU_RUNTIME_DIGEST"
    )
    try:
        parse = runpy.run_path(str(runtime.gate.SCANNER))["scan_report"]
        record = parse(payload, actual_manifest)
        runtime.require_report(
            "postgres",
            {"image_id": actual_manifest, **record},
            actual_manifest,
            payload,
        )
        candidates = [
            row
            for row in payload["Results"]
            if row.get("Target") == GOSU_TARGET
        ]
        runtime.required(
            len(candidates) == 1
            and candidates[0]["Class"] == "lang-pkgs"
            and candidates[0]["Type"] == "gobinary",
            "PG_GOSU_TARGET_COVERAGE",
        )
        versions = [
            pkg["Version"]
            for pkg in candidates[0]["Packages"]
            if pkg["Name"] == "stdlib"
        ]
        runtime.required(
            versions == [GO_STDLIB_VERSION], "PG_GOSU_TOOLCHAIN_MISMATCH"
        )
    except (AttributeError, KeyError, TypeError) as err:
        raise ValueError("PG_GOSU_SCAN_SCHEMA") from err
