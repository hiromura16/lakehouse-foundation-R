"""公開台帳の整合検査は、合成証跡から検証し実資産を操作しない。"""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/docs/repository_catalog.py"
SCHEMA = ROOT / "docs/reports/repository-software-catalog.schema.json"

FIXTURE = {
    "source_commit": "a" * 40,
    "dirty": False,
    "summary": {"tracked_files": 3},
    "assets": [
        {
            "path": "samples/demo.py",
            "language_or_format": "python",
            "python": {"main_guard": True},
            "auto_calls": ["samples/input.py"],
        },
        {"path": "samples/input.py", "language_or_format": "python"},
        {
            "path": "compose.yaml",
            "compose": {
                "is_compose_candidate": True,
                "parse_status": "parsed",
                "services": [
                    {
                        "name": "sample",
                        "profiles": ["isolated"],
                        "image": {
                            "kind": "external",
                            "reference": "nginx:stable-alpine",
                        },
                    }
                ],
            },
        },
    ],
    "candidate_calls": [
        {
            "source": "samples/demo.py",
            "target": "samples/input.py",
            "mechanism": "python-import",
        }
    ],
}


class CatalogTests(unittest.TestCase):
    """同じソース版・範囲・関係・表示が保持されることを確認する。"""

    def setUp(self):
        """合成証跡と成果物を既存チェックアウトの外に作る。"""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        area = Path(temp.name)
        self.evidence = area / "evidence.json"
        self.catalog = area / "catalog.json"
        self.markdown = area / "catalog.md"
        self.write(self.evidence, FIXTURE)
        result = self.run_catalog()
        self.assertEqual(result.returncode, 0, result.stderr)

    @staticmethod
    def write(path, value):
        """テスト用JSONをUTF-8で書き出す。"""
        path.write_text(json.dumps(value), encoding="utf-8")

    def run_catalog(self, *flags):
        """生成・検証の実際のCLIを呼び出す。"""
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--evidence",
                str(self.evidence),
                "--catalog",
                str(self.catalog),
                "--markdown",
                str(self.markdown),
                *flags,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    def content(self):
        """生成済みの機械可読正本を読み込む。"""
        return json.loads(self.catalog.read_text(encoding="utf-8"))

    def test_schema_and_exact_candidate_edge(self):
        """実スキーマと呼出候補の両方向を検査する。"""
        result = self.content()
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        schema_type = jsonschema.Draft202012Validator
        schema_type.check_schema(schema)
        schema_type(schema).validate(result)
        by_id = {a["asset_id"]: a for a in result["assets"]}
        demo = by_id["file:samples/demo.py"]
        child = by_id["file:samples/input.py"]
        self.assertEqual(len(demo["auto_calls"]), 1)
        self.assertEqual(len(child["auto_called_by"]), 1)
        self.assertEqual(demo["reviewed_calls"], [])
        self.assertIsNone(demo["last_reviewed_commit"])
        service = by_id["compose-service:compose.yaml#sample"]
        self.assertEqual(service["asset_kind"], "configuration")
        self.assertEqual(service["lifecycle_scope"], ["standard-runtime"])
        self.assertEqual(service["association_status"], "linked-static")
        self.assertEqual(
            service["component_associations"][0]["asset_id"], "product:nginx"
        )
        self.assertEqual(result["compose_association_gaps"], [])
        self.assertEqual(self.run_catalog("--check").returncode, 0)

    def test_dirty_evidence_is_rejected(self):
        """明示されたdirty証跡を正式台帳へ変換しない。"""
        ev = copy.deepcopy(FIXTURE)
        ev["dirty"] = True
        self.write(self.evidence, ev)
        result = self.run_catalog()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("クリーン", result.stderr)

    def test_duplicate_id_is_rejected(self):
        """ID重複が見つかったら成果物を承認しない。"""
        catalog = self.content()
        catalog["assets"].append(catalog["assets"][0])
        self.write(self.catalog, catalog)
        result = self.run_catalog("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("重複", result.stderr)

    def test_missing_file_entrypoint_or_service_is_rejected(self):
        """生成対象の入口・Composeサービスなどに未登録があれば失敗する。"""
        for missing in (
            "file:samples/demo.py",
            "compose-service:compose.yaml#sample",
        ):
            with self.subTest(missing=missing):
                catalog = self.content()
                catalog["assets"] = [
                    a for a in catalog["assets"] if a["asset_id"] != missing
                ]
                self.write(self.catalog, catalog)
                result = self.run_catalog("--check")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("登録範囲", result.stderr)
                self.assertEqual(self.run_catalog().returncode, 0)

    def test_inexact_service_link_is_rejected(self):
        """存在する無関係な資産に差し替えられた関連を拒否する。"""
        catalog = self.content()
        service = next(
            a
            for a in catalog["assets"]
            if a["record_type"] == "compose-service"
        )
        service["component_associations"][0]["asset_id"] = "product:kafka"
        self.write(self.catalog, catalog)
        result = self.run_catalog("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("リンク", result.stderr)

    def test_stale_markdown_is_rejected(self):
        """JSONと別ソースの人向け資料を受け入れない。"""
        md = self.markdown.read_text(encoding="utf-8")
        self.markdown.write_text(
            md.replace("a" * 40, "b" * 40), encoding="utf-8"
        )
        result = self.run_catalog("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Markdown", result.stderr)

    def test_sensitive_value_is_rejected_without_echo(self):
        """検出した非公開値をエラー本文へ再掲しない。"""
        catalog = self.content()
        marker = "/".join(("", "home", "synthetic-example", "private-value"))
        catalog["assets"][0]["primary_responsibility"] = marker
        self.write(self.catalog, catalog)
        result = self.run_catalog("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("非公開情報", result.stderr)
        self.assertNotIn(marker, result.stderr)
