"""Validate the isolated PostgreSQL candidate without starting containers."""

import copy
import unittest
from dataclasses import replace
from pathlib import Path

from tests.integration.sqlserver.postgres_gosu_evidence import (
    VerifiedPostgresArchive,
    require_postgres_gosu_report,
)


class PostgresGosuEvidenceTest(unittest.TestCase):
    """Check exact toolchain evidence and rejected scan/identity gaps."""

    def setUp(self):
        self.image = VerifiedPostgresArchive(
            manifest="sha256:" + "1" * 64,
            config="sha256:" + "2" * 64,
            diff_ids=("sha256:" + "3" * 64, "sha256:" + "4" * 64),
        )
        diffs = list(self.image.diff_ids)
        self.raw = {
            "Metadata": {
                "ImageID": self.image.config,
                "DiffIDs": list(diffs),
                "OS": {"Family": "alpine"},
                "ImageConfig": {
                    "os": "linux",
                    "architecture": "amd64",
                    "rootfs": {"type": "layers", "diff_ids": list(diffs)},
                },
            },
            "Results": [
                {
                    "Class": "os-pkgs",
                    "Type": "alpine",
                    "Packages": [{"Name": "base"}],
                },
                {
                    "Class": "lang-pkgs",
                    "Type": "gobinary",
                    "Target": "usr/local/bin/gosu",
                    "Packages": [{"Name": "stdlib", "Version": "v1.27.4"}],
                },
            ],
        }

    def validate(self, raw, *, image=None, launched_manifest=None):
        image = image or self.image
        image_id = launched_manifest or self.image.manifest
        require_postgres_gosu_report(raw, image, image_id)

    def test_runtime_binds_distinct_manifest_and_config(self):
        with self.assertRaisesRegex(ValueError, "PG_GOSU_RUNTIME_DIGEST"):
            self.validate(self.raw, launched_manifest=self.image.config)
        swapped = replace(
            self.image,
            manifest=self.image.config,
            config=self.image.manifest,
        )
        with self.assertRaisesRegex(ValueError, "IMAGE_ID_CHANGED"):
            self.validate(
                self.raw, image=swapped, launched_manifest=swapped.manifest
            )
        collapsed = replace(self.image, config=self.image.manifest)
        with self.assertRaisesRegex(ValueError, "PG_GOSU_RUNTIME_DIGEST"):
            self.validate(self.raw, image=collapsed)

    def test_scan_and_config_both_bind_ordered_diff_ids(self):
        for field in ("DiffIDs", "Config"):
            with self.subTest(field=field):
                raw = copy.deepcopy(self.raw)
                if field == "DiffIDs":
                    raw["Metadata"]["DiffIDs"].reverse()
                else:
                    rootfs = raw["Metadata"]["ImageConfig"]["rootfs"]
                    rootfs["diff_ids"].reverse()
                with self.assertRaisesRegex(
                    ValueError, "PG_GOSU_SCAN_ROOTFS_MISMATCH"
                ):
                    self.validate(raw)

    def test_recipe_pins_source_inputs_and_preserves_base_config(self):
        project = Path(__file__).resolve().parents[1]
        dockerfile = (
            project / "infra/cdc-infrastructure/postgres-gosu/Dockerfile"
        ).read_text(encoding="utf-8")
        leaf = (
            "FROM --platform=linux/amd64 "
            "docker.io/library/postgres:18.7-alpine3.24@sha256:"
            "68e33adb18d9962952f00d5e3b8644305e10e375f98dd652bf6ee6a1836314ba"
        )
        layers = [line for line in dockerfile.splitlines() if line]
        bases = [line for line in layers if line.startswith("FROM ")]
        self.assertEqual(bases, [f"{leaf} AS build-gosu", leaf])
        first_final_layer = layers.index(leaf) + 1
        self.assertEqual(
            layers[first_final_layer:],
            [
                "COPY --from=build-gosu --chown=0:0 --chmod=0755 "
                "/out/gosu /usr/local/bin/gosu"
            ],
        )
        inputs = [
            line.split()[:3] for line in layers if line.startswith("ADD ")
        ]
        self.assertEqual(
            inputs,
            [
                [
                    "ADD",
                    "--checksum=sha256:"
                    "7226736c2339719cda28fbf3a54d71aa"
                    "63bcefe376e98cef00034268dab24840",
                    "https://go.dev/dl/go1.27.4.linux-amd64.tar.gz",
                ],
                [
                    "ADD",
                    "--checksum=sha256:"
                    "2b70da8a5480fafedc16bb1fc91b572f"
                    "064d03df736cbd91a616af2f1b66ab51",
                    "https://codeload.github.com/tianon/gosu/tar.gz/"
                    "29b939aa5bd4dc588af765b8248f6e39150d2565",
                ],
            ],
        )
        self.assertIn("RUN --network=none ", dockerfile)
        self.assertIn(
            "go build -mod=readonly -trimpath -buildvcs=false", dockerfile
        )

    def test_exact_gosu_target_and_patched_go(self):
        self.validate(self.raw)

    def test_missing_wrong_and_duplicate_gosu(self):
        for operation in ("target", "version", "duplicate"):
            with self.subTest(operation=operation):
                raw = copy.deepcopy(self.raw)
                gosu = raw["Results"][1]
                if operation == "target":
                    gosu["Target"] = "usr/local/bin/something-else"
                elif operation == "version":
                    gosu["Packages"][0]["Version"] = "v1.24.6"
                else:
                    raw["Results"].append(copy.deepcopy(gosu))
                with self.assertRaisesRegex(ValueError, "^PG_GOSU_"):
                    self.validate(raw)

    def test_reports_for_other_images_and_uncovered_os_are_denied(self):
        self.raw["Metadata"]["ImageID"] = self.image.manifest
        with self.assertRaisesRegex(ValueError, "IMAGE_ID_CHANGED"):
            self.validate(self.raw)
        self.raw["Metadata"]["ImageID"] = self.image.config
        self.raw["Results"][0]["Packages"] = []
        with self.assertRaisesRegex(ValueError, "SCAN_COVERAGE"):
            self.validate(self.raw)

    def test_no_critical_exception_even_for_the_old_gosu_cve(self):
        self.raw["Results"][1]["Vulnerabilities"] = [
            {
                "VulnerabilityID": "CVE-2025-68121",
                "Severity": "CRITICAL",
                "FixedVersion": "1.24.13",
            },
        ]
        with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
            self.validate(self.raw)
