"""静的な台帳収集の境界を、使い捨てのGitリポジトリで検証する。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "collect_repository_inventory.py"
)


def git(repo, *args):
    """設定済みの利用者情報に依存せず合成リポジトリを扱う。"""
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True
    ).strip()


def put(repo, path, contents):
    """テスト専用ファイルを用意する。"""
    output = repo / path
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(contents, encoding="utf-8")
    return output


def setup_repo(tmp_path):
    """既知の実行資産と、出力してはいけない合成値を登録する。"""
    repo = tmp_path / "checkout"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.email", "inventory@example.invalid")
    git(repo, "config", "user.name", "Inventory Fixture")
    git(
        repo,
        "remote",
        "add",
        "origin",
        "https://github.com/sample-id/sample-repo",
    )
    put(repo, "scripts/worker.py", 'if __name__ == "__main__":\n    pass\n')
    put(
        repo, "scripts/launch.sh", "#!/bin/sh\npython -m scripts.worker\n"
    ).chmod(0o755)
    put(
        repo,
        "docs.txt",
        "https://github.com/sample-id/sample-repo/blob/main/x\n"
        "https://registry.corp.invalid/private?credential=synthetic-123#priva"
        "te\n"
        "https://docs.python.org/3/?tracking=synthetic-456#private\n",
    )
    put(
        repo,
        ".env.example",
        "=".join(("APP_PASSWORD", "00")) + "\n",
    )
    put(repo, "test.secret.ini", "[main]\nOWNER_TOKEN=synthetic-000\n")
    outside = put(tmp_path, "outside.txt", "synthetic-outside-only")
    (repo / "escape.py").symlink_to(outside)
    put(
        repo,
        "compose.yaml",
        """
services:
  local:
    image: &shared "${IMAGE:?must be set}"
    command: ["python", "-m", "scripts.worker"]
    ports: !reset []
  alias:
    image: *shared
""",
    )
    put(
        repo,
        ".github/workflows/test.yml",
        """
jobs:
  fixtures:
    steps:
      - uses: actions/checkout@v4
      - run: python scripts/worker.py
""",
    )
    git(repo, "add", "--all")
    git(repo, "commit", "-m", "Synthetic fixture")
    return repo


def run(repo, out, *args):
    """公開CLIを実際に呼ぶ。"""
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--root",
            str(repo),
            "--output",
            str(out),
            *args,
        ],
        text=True,
        capture_output=True,
        check=False,
    )


class InventoryTests(unittest.TestCase):
    """配備資産を実行せず、収集の入出力境界を検証する。"""

    def setUp(self):
        """各検査を別々の使い捨てリポジトリで実行する。"""
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.tmp_path = Path(area.name)
        self.repo = setup_repo(self.tmp_path)

    def test_clean_tracked_tree_redacts_values_and_keeps_structure(self):
        """追跡済みリンクの実体や秘密値を出力しない。"""
        tmp_path, repo = self.tmp_path, self.repo
        out = tmp_path / "evidence.json"
        completed = run(repo, out)
        assert completed.returncode == 0, completed.stderr
        raw = out.read_text()
        for leaked in (
            "synthetic-123",
            "synthetic-456",
            "APP_PASSWORD=00",
            "synthetic-000",
            "synthetic-outside-only",
            "sample-id",
            "registry.corp.invalid",
            str(tmp_path),
            "#private",
            "must be set",
            "OWNER_TOKEN",
        ):
            assert leaked not in raw
        data = json.loads(raw)
        assert (
            data["source_commit"]
            == data["repository"]["head"]
            == git(repo, "rev-parse", "HEAD")
        )
        assert data["dirty"] is False
        assert data["summary"]["posix_executable_files"] == 1
        assert data["summary"]["python_files"] == 2  # リンク名を含む追跡パス
        assert data["summary"]["detected_python_entrypoints"] == 1
        assert data["redaction_summary"]["self-repository-url"] == 1
        assert data["redaction_summary"]["tracked-link-omitted"] == 1
        assert data["redaction_summary"]["url-query"] == 2
        assert "https://docs.python.org" in raw
        files = {entry["path"]: entry for entry in data["assets"]}
        assert files[".env.example"]["config_key_names"] == ["APP_PASSWORD"]
        assert files["escape.py"]["git_object_kind"] == "symlink"
        assert files["scripts/worker.py"]["python"]["main_guard"]
        if (
            files["compose.yaml"]["compose"]["parse_status"]
            == "pyyaml-not-installed"
        ):
            self.skipTest("信頼されたPyYAMLがない")
        assert data["summary"]["workflow_jobs"] == 1
        assert data["summary"]["compose_services"] == 2
        assert all(
            service["image"] == {"kind": "variable", "variables": ["IMAGE"]}
            for service in files["compose.yaml"]["compose"]["services"]
        )
        assert {
            edge["mechanism"]
            for edge in data["candidate_calls"]
            if edge["target"] == "scripts/worker.py"
        } == {"shell-command", "compose-command", "workflow-run"}

    def test_dirty_tree_fails_closed_and_allow_dirty_reads_head(self):
        """調査モードでも未追跡・未コミット内容は取り込まない。"""
        tmp_path, repo = self.tmp_path, self.repo
        put(repo, ".env.example", "UNCOMMITTED_SECRET=obviously-private\n")
        put(repo, "untracked.py", "raise RuntimeError('do not run')")
        out = tmp_path / "evidence.json"
        rejected = run(repo, out)
        assert rejected.returncode != 0
        assert "REPOSITORY_MUST_BE_CLEAN" in rejected.stderr
        assert not out.exists()
        allowed = run(repo, out, "--allow-dirty")
        assert allowed.returncode == 0, allowed.stderr
        raw = out.read_text()
        assert "UNCOMMITTED_SECRET" not in raw and "untracked.py" not in raw
        assert json.loads(raw)["dirty"] is True

    def _assert_yaml_candidate_needs_review(self, body):
        """未知タグ・循環・重複・構文エラーを正規表現で推測しない。"""
        tmp_path, repo = self.tmp_path, self.repo
        put(repo, "compose.yaml", body)
        git(repo, "add", "compose.yaml")
        git(repo, "commit", "-m", "Replace synthetic Compose")
        out = tmp_path / "evidence.json"
        assert run(repo, out).returncode == 0
        files = {x["path"]: x for x in json.loads(out.read_text())["assets"]}
        compose = files["compose.yaml"]["compose"]
        if compose["parse_status"] == "pyyaml-not-installed":
            self.skipTest("信頼されたPyYAMLがない")
        self.assertNotEqual(compose["parse_status"], "ok")
        self.assertTrue(compose["needs_review"])
        self.assertNotIn("services", compose)

    def test_yaml_syntax_error(self):
        """途中で終わる構造は未解析とする。"""
        self._assert_yaml_candidate_needs_review("services: [")

    def test_yaml_alias_cycle(self):
        """循環するエイリアスを展開しない。"""
        self._assert_yaml_candidate_needs_review(
            "services: &loop { worker: *loop }"
        )

    def test_yaml_duplicate_keys(self):
        """重複キーを暗黙に上書きしない。"""
        self._assert_yaml_candidate_needs_review(
            "services: {worker: {}, worker: {}}"
        )

    def test_yaml_unsupported_tag(self):
        """未知タグを実行も推測もしない。"""
        self._assert_yaml_candidate_needs_review(
            "services: !unsupported {worker: {}}"
        )

    def test_git_status_does_not_run_configured_filter(self):
        """dirty検査は履歴に登録された属性の外部プログラムを実行しない。"""
        tmp_path, repo = self.tmp_path, self.repo
        put(repo, ".gitattributes", "docs.txt filter=inventory-fixture\n")
        git(repo, "add", ".gitattributes")
        git(repo, "commit", "-m", "Add synthetic attribute")
        witness = tmp_path / "filter-was-run"
        git(
            repo,
            "config",
            "filter.inventory-fixture.clean",
            f"touch {witness}; cat",
        )
        put(repo, "docs.txt", "modified synthetic text with length change")
        rejected = run(repo, tmp_path / "out.json")
        assert rejected.returncode != 0
        assert "REPOSITORY_MUST_BE_CLEAN" in rejected.stderr
        assert not witness.exists()
