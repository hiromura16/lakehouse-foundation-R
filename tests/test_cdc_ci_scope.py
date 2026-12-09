"""CDCの自動範囲を外部サービスなしで確認する。"""

import runpy
import subprocess
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".github/scripts/foundation-r-cdc-scope.py"
)
SCOPE = runpy.run_path(str(SCRIPT))["cdc_scope"]
OWNER = "hiromura16/lakehouse-foundation-R"


class ScopeTest(unittest.TestCase):
    """ソースは常時、CDC実行は対象変更だけを選ぶ。"""

    def decision(self, paths, **event):
        env = {
            "CDC_REPOSITORY": OWNER,
            "CDC_HEAD_REPOSITORY": OWNER,
            "CDC_EVENT": "pull_request",
            "CDC_BASE": "main",
            "CDC_BEFORE": "a" * 40,
            "CDC_HEAD": "b" * 40,
        }
        env.update(event)
        calls = []

        def diff(args, **kwargs):
            calls.append((args, kwargs))
            return ("\0".join(paths) + "\0").encode()

        return SCOPE(env, diff), calls

    def test_generic_and_shared_inputs(self):
        for path in (
            "tests/integration/generic_cdc/run.sh",
            "tests/integration/sqlserver/cdc_infrastructure_fedora.py",
            "tests/integration/sqlserver/cdc_fedora_reviewed_lock.py",
            "tests/integration/sqlserver/cdc_poc_runtime_images.py",
            "infra/cdc-infrastructure/connect.Dockerfile",
            "tools/quality/image-security-scan.py",
            ".dockerignore",
            "native/models.py",
            "medallion/gold/demo.sql",
        ):
            with self.subTest(path=path):
                self.assertTrue(self.decision([path])[0])

    def test_plain_docs_and_non_cdc_systems_skip(self):
        skips = ["README.md", "docs/testing/CI.md", "renovate.json"]
        self.assertFalse(self.decision(skips)[0])
        self.assertFalse(self.decision([])[0])

    def test_mixed_diff_and_stacked_boundaries(self):
        """共通修正は取り込み、forkと対象外イベントは除く。"""
        path = "native/storage.py"
        self.assertTrue(self.decision(["README.md", path])[0])
        self.assertTrue(
            self.decision([path], CDC_BASE="codex/generic-cdc-pg-iceberg")[0]
        )
        for outside in (
            {"CDC_EVENT": "push"},
            {"CDC_BASE": "other"},
            {"CDC_REPOSITORY": "another/repo"},
            {"CDC_HEAD_REPOSITORY": "another/repo"},
        ):
            self.assertEqual(self.decision([path], **outside), (False, []))

    def test_manual_defaults_off_and_can_opt_in(self):
        self.assertEqual(
            self.decision(
                [],
                CDC_EVENT="workflow_dispatch",
            ),
            (False, []),
        )
        self.assertEqual(
            self.decision(
                [],
                CDC_EVENT="workflow_dispatch",
                CDC_MANUAL="true",
            ),
            (True, []),
        )

    def test_uncertain_diff_fails_closed(self):
        self.assertEqual(self.decision([], CDC_HEAD="HEAD"), (True, []))
        self.assertTrue(
            SCOPE(
                {
                    "CDC_REPOSITORY": OWNER,
                    "CDC_HEAD_REPOSITORY": OWNER,
                    "CDC_EVENT": "pull_request",
                    "CDC_BASE": "main",
                    "CDC_BEFORE": "a" * 40,
                    "CDC_HEAD": "b" * 40,
                },
                self.missing_ref,
            )
        )

    @staticmethod
    def missing_ref(*args, **kwargs):
        """gitが比較元を取得できない場合を合成する。"""
        raise subprocess.CalledProcessError(128, args[0])
