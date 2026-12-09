"""Validate final merged-filesystem scan evidence for the PG gosu fixture."""

import runpy
from dataclasses import dataclass

from tests.integration.sqlserver import cdc_poc_runtime_images as runtime

GOSU_TARGET = "usr/local/bin/gosu"
GO_STDLIB_VERSION = "v1.27.4"


@dataclass(frozen=True)
class VerifiedPostgresArchive:
    """Identity received from the verified final OCI archive."""

    manifest: str
    config: str
    diff_ids: tuple[str, ...]


def require_postgres_gosu_report(payload, image, launched_manifest):
    """Bind the runtime manifest and archive-scan config without waivers."""
    runtime.required(
        isinstance(image, VerifiedPostgresArchive)
        and runtime.gate.digest(image.manifest)
        and runtime.gate.digest(image.config)
        and image.manifest != image.config
        and launched_manifest == image.manifest
        and type(image.diff_ids) is tuple
        and bool(image.diff_ids)
        and all(runtime.gate.digest(value) for value in image.diff_ids),
        "PG_GOSU_RUNTIME_DIGEST",
    )
    try:
        parse = runpy.run_path(str(runtime.gate.SCANNER))["scan_report"]
        record = parse(payload, image.config)
        metadata = payload["Metadata"]
        runtime.required(
            metadata.get("DiffIDs") == list(image.diff_ids)
            and runtime.images.layer_diff_ids(metadata["ImageConfig"])
            == list(image.diff_ids),
            "PG_GOSU_SCAN_ROOTFS_MISMATCH",
        )
        runtime.require_report(
            "postgres",
            {"image_id": image.config, **record},
            image.config,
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
