"""実 XDG や資格情報には触れず、CDC の配置契約を検証する。"""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.cdc_config_layout import Layout
from scripts.cdc_config_placement import (
    AuditCandidate,
    ConfigPlacementError,
    audit_paths,
    init_config,
)
from scripts.cdc_table_config import load_table_config


class ConfigPlacementTests(unittest.TestCase):
    """一時ディレクトリ内で、初期化と読み取り専用監査を検証する。"""

    def setUp(self):
        """XDG に相当するパスをテストごとに隔離する。"""
        self.temporary = tempfile.TemporaryDirectory(prefix="cdc-placement-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.layout = Layout(
            config=self.root / "xdg-config" / "foundation-r" / "cdc",
            data=self.root / "xdg-data" / "foundation-r" / "cdc",
            state=self.root / "xdg-state" / "foundation-r" / "cdc",
            cache=self.root / "xdg-cache" / "foundation-r" / "cdc",
            runtime=self.root / "xdg-runtime" / "foundation-r" / "cdc",
        )

    def assert_error(self, code, action, *args, **kwargs):
        """利用者のパスや値を含まない診断だけが得られる。"""
        with self.assertRaises(ConfigPlacementError) as result:
            action(*args, **kwargs)
        self.assertEqual(result.exception.code, code)
        self.assertEqual(str(result.exception), code)

    def test_init_only_builds_private_directories_and_synthetic_table_example(
        self,
    ):
        """初回は既知の非秘密ファイルだけを所有者専用で作る。"""
        result = init_config(self.layout)
        self.assertEqual(result["next_files"], [str(self.layout.tables)])
        self.assertIn(str(self.layout.config), result["created_paths"])
        self.assertIn(str(self.layout.tables), result["created_paths"])
        for path in (
            self.layout.config,
            self.layout.config / "sources",
            self.layout.config / "tables",
            self.layout.config / "profiles",
            self.layout.config / "conf.d",
            self.layout.secrets,
            self.layout.secrets / "sqlserver",
            self.layout.secrets / "kafka",
            self.layout.secrets / "tls",
        ):
            info = path.stat()
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
            self.assertEqual(info.st_uid, os.geteuid())
        self.assertEqual(
            stat.S_IMODE(self.layout.tables.stat().st_mode), 0o600
        )
        self.assertEqual(
            load_table_config(self.layout.tables).enabled_tables,
            ("dbo.sample_records",),
        )
        self.assertEqual(
            [path for path in self.layout.config.rglob("*") if path.is_file()],
            [self.layout.tables],
        )
        for untouched in (
            self.layout.data,
            self.layout.state,
            self.layout.cache,
            self.layout.runtime,
            self.layout.main_config,
        ):
            self.assertFalse(untouched.exists())

    def test_existing_files_and_their_metadata_are_preserved(self):
        """再実行で変更済みテンプレート、他の設定、秘密を触らない。"""
        init_config(self.layout)
        config = self.layout.main_config
        secret = self.layout.secrets / "sqlserver" / "synthetic"
        self.layout.tables.write_bytes(b"locally edited")
        config.write_bytes(b"existing config")
        secret.write_bytes(b"synthetic marker; not a credential")
        for path in (config, secret):
            path.chmod(0o600)
        protected = (self.layout.tables, config, secret)
        before = [(path.read_bytes(), path.stat()) for path in protected]
        repeat = init_config(self.layout)
        after = [(path.read_bytes(), path.stat()) for path in protected]
        self.assertEqual(repeat["created_paths"], [])
        self.assertEqual(repeat["kept_templates"], [str(self.layout.tables)])
        self.assertEqual(before, after)

    def test_init_declines_bad_profile_existing_tree_and_path_shapes(self):
        """未知プロファイル、Git、相対パスや不安全な設定先を拒否。"""
        self.assert_error(
            "CDC_PLACEMENT_INVALID_PROFILE",
            init_config,
            self.layout,
            profile="../unexpected",
        )
        self.assertFalse(self.layout.config.exists())
        repo = self.root / "checkout"
        repo.mkdir(mode=0o700)
        (repo / ".git").write_text("gitdir: elsewhere")
        for forbidden, error in (
            (repo / "config", "CDC_PLACEMENT_INSIDE_CHECKOUT"),
            (Path("relative"), "CDC_PLACEMENT_INVALID_PATH"),
            (self.root / ".." / "target", "CDC_PLACEMENT_INVALID_PATH"),
            (self.root / "bad\0path", "CDC_PLACEMENT_INVALID_PATH"),
        ):
            layout = Layout(
                forbidden,
                self.layout.data,
                self.layout.state,
                self.layout.cache,
                self.layout.runtime,
            )
            self.assert_error(error, init_config, layout)
        self.assertFalse((repo / "config").exists())
        self.layout.config.mkdir(parents=True, mode=0o700)
        self.layout.config.chmod(0o755)
        self.assert_error(
            "CDC_PLACEMENT_UNSAFE_DIRECTORY", init_config, self.layout
        )
        self.assertEqual(
            stat.S_IMODE(self.layout.config.stat().st_mode), 0o755
        )

    def test_init_rejects_a_symlink_before_creating_other_subtrees(self):
        """親ディレクトリやテンプレートへのリンクは辿らない。"""
        self.layout.config.mkdir(parents=True, mode=0o700)
        self.layout.tables.parent.mkdir(mode=0o700)
        outside = self.root / "elsewhere.json"
        outside.write_bytes(b"unmodified")
        self.layout.tables.symlink_to(outside)
        self.assert_error(
            "CDC_PLACEMENT_UNSAFE_PATH", init_config, self.layout
        )
        self.assertEqual(outside.read_bytes(), b"unmodified")
        self.assertFalse((self.layout.config / "sources").exists())
        self.layout.tables.unlink()
        self.layout.tables.parent.rmdir()
        external = self.root / "elsewhere"
        external.mkdir(mode=0o700)
        self.layout.tables.parent.symlink_to(
            external, target_is_directory=True
        )
        self.assert_error(
            "CDC_PLACEMENT_INITIALIZATION_FAILED", init_config, self.layout
        )
        self.assertEqual(list(external.iterdir()), [])

    def test_audit_reads_metadata_without_opening_credential_contents(self):
        """ファイル内容の読み取りを禁止しても監査が完了する。"""
        source = self.root / "synthetic-private"
        source.write_bytes(b"synthetic marker; not a credential")
        source.chmod(0o600)
        destination = self.layout.secrets / "sqlserver" / "migrated"
        before = source.stat()
        candidate = AuditCandidate("secret", source, destination)
        original = os.open

        def directories_only(path, flags, *args, **kwargs):
            self.assertTrue(flags & os.O_DIRECTORY)
            return original(path, flags, *args, **kwargs)

        with mock.patch(
            "scripts.cdc_config_placement.os.open",
            side_effect=directories_only,
        ):
            report = audit_paths(
                self.layout, (candidate,), git_tracked=(source,)
            )
        self.assertTrue(report["dry_run"])
        record = report["paths"][0]
        self.assertEqual(record["source"], str(source))
        self.assertEqual(record["suggested"], str(destination))
        self.assertEqual(record["uid"], before.st_uid)
        self.assertEqual(record["gid"], before.st_gid)
        self.assertEqual(record["mode"], "0600")
        self.assertTrue(record["may_contain_secret"])
        self.assertTrue(record["git_tracked"])
        self.assertFalse(record["collision"])
        self.assertEqual(before, source.stat())
        self.assertFalse(self.layout.config.exists())

    def test_audit_flags_duplicate_destinations_and_existing_collisions(self):
        """移行先が同じ、または既存ファイルがある場合を区別する。"""
        old_a = self.root / "source-a"
        old_b = self.root / "source-b"
        old_a.write_bytes(b"a")
        init_config(self.layout)
        target = self.layout.tables
        tasks = (
            AuditCandidate("config", old_b, target),
            AuditCandidate("config", target, target),
            AuditCandidate("config", old_a, target),
        )
        report = audit_paths(self.layout, tasks)
        records = {row["source"]: row for row in report["paths"]}
        self.assertTrue(records[str(old_a)]["collision"])
        self.assertTrue(records[str(old_b)]["collision"])
        self.assertFalse(records[str(old_b)]["exists"])
        self.assertTrue(records[str(target)]["already_in_place"])
        self.assertIsNone(records[str(old_a)]["git_tracked"])
        self.assert_error(
            "CDC_PLACEMENT_DUPLICATE_SOURCE",
            audit_paths,
            self.layout,
            (tasks[0], tasks[0]),
        )

    def test_audit_rejects_links_and_destination_outside_kind_root(self):
        """リンク先や秘密ルート以外への推奨先を認めない。"""
        outside = self.root / "external"
        outside.mkdir()
        source = outside / "synthetic"
        source.write_bytes(b"keep")
        link = self.root / "link"
        link.symlink_to(outside, target_is_directory=True)
        target = self.layout.secrets / "tls" / "migrate"
        self.assert_error(
            "CDC_PLACEMENT_UNSAFE_PATH",
            audit_paths,
            self.layout,
            (AuditCandidate("secret", link / "synthetic", target),),
        )
        direct = self.root / "direct-link"
        direct.symlink_to(source)
        self.assert_error(
            "CDC_PLACEMENT_UNSAFE_PATH",
            audit_paths,
            self.layout,
            (AuditCandidate("secret", direct, target),),
        )
        for kind, bad_target in (
            ("secret", source),
            ("config", target),
        ):
            self.assert_error(
                "CDC_PLACEMENT_OUTSIDE_STANDARD_ROOT",
                audit_paths,
                self.layout,
                (AuditCandidate(kind, source, bad_target),),
            )
        self.assertEqual(source.read_bytes(), b"keep")
