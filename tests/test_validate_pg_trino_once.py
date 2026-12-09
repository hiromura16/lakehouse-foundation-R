"""Check pinned Syft's exact OCI metadata meanings without a registry."""

import base64
import json
import unittest
from unittest.mock import patch

from scripts import cdc_infrastructure_images as images
from tests.integration.sqlserver import validate_pg_trino_once as proof


class SyftDiffIdValidationTest(unittest.TestCase):
    """Exercise authentic registry Digest versus Syft DiffID distinctions."""

    def setUp(self):
        self.compressed = ["sha256:" + value * 64 for value in "12"]
        self.diff_ids = ["sha256:" + value * 64 for value in "34"]
        self.config = {
            "os": "linux",
            "architecture": "amd64",
            "rootfs": {"type": "layers", "diff_ids": self.diff_ids},
        }
        raw_config = json.dumps(self.config).encode()
        self.config_id = images.digest(raw_config)
        self.manifest = {
            "schemaVersion": 2,
            "config": {"digest": self.config_id},
            "layers": [{"digest": value} for value in self.compressed],
        }
        raw_manifest = json.dumps(self.manifest).encode()
        self.manifest_id = images.digest(raw_manifest)
        self.metadata = {
            "manifestDigest": self.manifest_id,
            "manifest": base64.b64encode(raw_manifest).decode(),
            "config": base64.b64encode(raw_config).decode(),
            "architecture": "amd64",
            "os": "linux",
        }
        self.sbom = {
            "source": {"metadata": self.metadata},
            "distro": {"id": "hummingbird"},
            "artifacts": [
                {"id": "rpm-id", "type": "rpm", "name": "test", "version": "1"}
            ],
        }

    def verify(self, layer_ids):
        self.metadata["layers"] = [{"digest": value} for value in layer_ids]
        with patch.object(proof, "TRINO", self.manifest_id):
            return proof.validate_trino_sbom(
                self.sbom, self.manifest, self.config_id, self.config
            )

    def test_report_uses_ordered_uncompressed_configuration_diffids(self):
        self.assertEqual(self.verify(self.diff_ids), {("rpm-id", "test", "1")})

    def test_blob_digest_order_and_incomplete_report_are_not_accepted(self):
        for wrong in (self.compressed, self.diff_ids[::-1], self.diff_ids[:1]):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.verify(wrong)

    def test_config_rehash_is_still_required(self):
        self.metadata["config"] = base64.b64encode(b"{}").decode()
        with self.assertRaises(ValueError):
            self.verify(self.diff_ids)
