"""Validate the isolated PostgreSQL candidate without starting containers."""

import copy
import unittest
from pathlib import Path

from tests.integration.sqlserver.postgres_gosu_evidence import (
    require_postgres_gosu_report,
)


class PostgresGosuEvidenceTest(unittest.TestCase):
    """Check exact toolchain evidence and rejected scan/identity gaps."""

    def setUp(self):
        self.ident = "sha256:" + "1" * 64
        self.raw = {
            "Metadata": {
                "ImageID": self.ident,
                "OS": {"Family": "alpine"},
                "ImageConfig": {"os": "linux", "architecture": "amd64"},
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
        require_postgres_gosu_report(self.raw, self.ident)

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
                    require_postgres_gosu_report(raw, self.ident)

    def test_reports_for_other_images_and_uncovered_os_are_denied(self):
        with self.assertRaisesRegex(ValueError, "IMAGE_ID_CHANGED"):
            require_postgres_gosu_report(self.raw, "sha256:" + "2" * 64)
        self.raw["Results"][0]["Packages"] = []
        with self.assertRaisesRegex(ValueError, "SCAN_COVERAGE"):
            require_postgres_gosu_report(self.raw, self.ident)

    def test_no_critical_exception_even_for_the_old_gosu_cve(self):
        self.raw["Results"][1]["Vulnerabilities"] = [
            {
                "VulnerabilityID": "CVE-2025-68121",
                "Severity": "CRITICAL",
                "FixedVersion": "1.24.13",
            },
        ]
        with self.assertRaisesRegex(ValueError, "TRIVY_CRITICAL"):
            require_postgres_gosu_report(self.raw, self.ident)
