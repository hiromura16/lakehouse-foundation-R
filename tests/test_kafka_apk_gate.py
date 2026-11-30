"""Kafkaの隔離検査がAlpineのパッケージ台帳を正しく解釈するか試す。"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parent
    / "integration/sqlserver/verify-kafka-apk.sh"
)
MOCK_APK = """#!/bin/sh
case "$1:$2:$3" in
  list:--manifest:brotli-libs) printf '%s\\n' "$BROTLI_MANIFEST";;
  list:--manifest:libexpat) printf '%s\\n' "$EXPAT_MANIFEST";;
  version:-t:1.2.0-r1) printf '%s\\n' '<';;
  version:-t:1.2.1-r0) printf '%s\\n' '=';;
  version:-t:2.11.0-r0) printf '%s\\n' '>';;
  *) exit 2;;
esac
"""


class KafkaApkGateTest(unittest.TestCase):
    """最小版の適用と読み取れない台帳の拒否を確認する。"""

    def run_gate(self, brotli):
        """検証スクリプトの入力だけを仮のapkで置き換える。"""
        with tempfile.TemporaryDirectory() as directory:
            apk = Path(directory) / "apk"
            apk.write_text(MOCK_APK, encoding="utf-8")
            apk.chmod(0o700)
            return subprocess.run(
                ["/bin/sh", str(SCRIPT)],
                env={
                    "PATH": f"{directory}:{os.defpath}",
                    "BROTLI_MANIFEST": brotli,
                    "EXPAT_MANIFEST": "libexpat 2.11.0-r0",
                },
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )

    def test_current_manifest_is_accepted(self):
        result = self.run_gate("brotli-libs 1.2.1-r0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout, "brotli-libs=1.2.1-r0\nlibexpat=2.11.0-r0\n"
        )

    def test_stale_manifest_is_rejected(self):
        result = self.run_gate("brotli-libs 1.2.0-r1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("KAFKA_APK_MINIMUM_NOT_MET=brotli-libs", result.stderr)

    def test_bad_or_missing_manifest_is_rejected(self):
        for manifest in (
            "",
            "brotli-libs: package description",
            "brotli-libs 1.2.1-r0\nbrotli-libs 1.2.1-r0",
        ):
            with self.subTest(manifest=manifest):
                result = self.run_gate(manifest)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "KAFKA_APK_MANIFEST_INVALID=brotli-libs", result.stderr
                )
