"""合成 UID 境界テストの安全な作業ディレクトリを検査する。"""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "tests/integration/sqlserver"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    from cdc_infrastructure_uid_probe import (
        PROBE_FILES,
        ProbeError,
        stage_sources,
    )


class HostUidStagingTest(unittest.TestCase):
    """生の秘密ファイルを複写せず、許可コードの内容と権限を照合する。"""

    def test_allowlisted_public_sources_are_copied_verbatim_under_umask(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "src"
            previous = os.umask(0o077)
            try:
                stage_sources(ROOT, target)
            finally:
                os.umask(previous)
            actual = {
                str(path.relative_to(target))
                for path in target.rglob("*")
                if path.is_file()
            }
            self.assertEqual(actual, set(PROBE_FILES))
            for name in actual:
                source = ROOT / name
                staged = target / name
                self.assertEqual(staged.read_bytes(), source.read_bytes())
                self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o444)
                self.assertEqual(staged.stat().st_uid, os.geteuid())
            for path in [target, *target.rglob("*")]:
                if path.is_dir():
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755)
            result = subprocess.run(
                [sys.executable, "-B", str(target / PROBE_FILES[0]), "--help"],
                cwd=target,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0)
            self.assertFalse(result.stderr)

    def test_nonregular_source_does_not_get_staged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "origin"
            (source / "scripts").mkdir(parents=True)
            (source / PROBE_FILES[0]).symlink_to(ROOT / PROBE_FILES[0])
            with self.assertRaisesRegex(ProbeError, "^UID_PROBE_SOURCE$"):
                stage_sources(source, root / "staged")
