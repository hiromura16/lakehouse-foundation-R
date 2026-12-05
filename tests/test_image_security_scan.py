"""スキャン台帳が不足や不一致を合格扱いしないことを確認する。"""

import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/quality/image-security-scan.py"
SPEC = importlib.util.spec_from_file_location("image_security_scan", SCRIPT)
SCAN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCAN)
IMAGE = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


class ScanEvidence(unittest.TestCase):
    """本物のコンテナやネットワークを使わずに検査結果の契約を確認する。"""

    def test_manifest_rejects_mutable_duplicate_and_missing_images(self):
        """1行1件の完全なイメージIDだけを受け入れる。"""
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "images"
            source.write_text(f"{IMAGE}\n{OTHER}\n", encoding="ascii")
            self.assertEqual(SCAN.image_ids(source, 2), [IMAGE, OTHER])
            for lines in (
                [IMAGE, IMAGE],
                [IMAGE],
                [IMAGE, "postgres:latest"],
                [IMAGE, OTHER + " "],
            ):
                with self.subTest(lines=lines):
                    source.write_text("\n".join(lines), encoding="ascii")
                    with self.assertRaisesRegex(ValueError, "MANIFEST"):
                        SCAN.image_ids(source, 2)

    def test_scan_separates_os_unavailable_from_no_vulnerabilities(self):
        """FedoraのJava結果だけでOS合格とみなさない。"""
        metadata = {"ImageID": IMAGE, "OS": {"Family": "fedora"}}
        report = {"Metadata": metadata, "Results": [{"Type": "jar"}]}
        self.assertFalse(SCAN.scan_report(report, IMAGE)["os_scanned"])
        report["Results"].append(
            {
                "Type": "fedora",
                "Class": "os-pkgs",
                "Packages": [{"Name": "example"}],
            }
        )
        self.assertTrue(SCAN.scan_report(report, IMAGE)["os_scanned"])
        with self.assertRaisesRegex(ValueError, "ID_CHANGED"):
            SCAN.scan_report(report, OTHER)

    def test_scan_counts_fix_status_per_package_type(self):
        """重大度と修正版有無の件数を混同しない。"""
        report = {
            "Metadata": {"ImageID": IMAGE, "OS": None},
            "Results": [
                {
                    "Type": "gobinary",
                    "Vulnerabilities": [
                        {"Severity": "HIGH", "FixedVersion": "1"},
                        {"Severity": "CRITICAL", "FixedVersion": "2"},
                        {"Severity": "CRITICAL"},
                    ],
                }
            ],
        }
        result = SCAN.scan_report(report, IMAGE)
        self.assertFalse(result["os_scanned"])
        self.assertEqual(
            result["counts"]["gobinary"],
            {
                "CRITICAL": {"fix_available": 1, "no_fix_listed": 1},
                "HIGH": {"fix_available": 1, "no_fix_listed": 0},
            },
        )

    def test_one_image_failure_cannot_hide_later_image(self):
        """DBを揃え、Docker限定で全件走査し、失敗の記録も残す。"""
        databases = {
            "Version": SCAN.VERSION,
            **{
                key: {"UpdatedAt": "2026-11-30T00:00:00Z"}
                for key in SCAN.DB_KEYS
            },
        }
        calls = []

        def fake(*args):
            calls.append(args)
            if "--version" in args:
                return json.dumps(databases).encode()
            if (
                "--download-db-only" in args
                or "--download-java-db-only" in args
            ):
                return b""
            if args[-1] == IMAGE:
                raise subprocess.CalledProcessError(1, args)
            return json.dumps(
                {"Metadata": {"ImageID": OTHER}, "Results": []}
            ).encode()

        with tempfile.TemporaryDirectory() as directory:
            _, results = SCAN.examine([IMAGE, OTHER], fake, Path(directory))
        self.assertIn("error", results[0])
        self.assertEqual(results[1]["image_id"], OTHER)
        scans = calls[-2:]
        self.assertTrue(all("docker" in args for args in scans))
        self.assertTrue(all("--skip-db-update" in args for args in scans))
        self.assertTrue(all("--skip-java-db-update" in args for args in scans))
