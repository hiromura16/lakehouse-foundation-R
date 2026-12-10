"""合成データと一時Git状態を使って、公開前の検査を試す。"""

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "tools/quality/check-source.py"
SPEC = importlib.util.spec_from_file_location("source_checker", CHECKER)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


# 公開用の合成試験データ。mainにVisionのファイルがある必要はない。
CATALOG_EXAMPLE = json.dumps(
    {
        "lan_host": ".".join(("192", "0", "2", "4")),
        "tailscale_host": ".".join(("198", "51", "100", "14")),
        "lakehouse_lan_guide_url": "http://"
        + ".".join(("192", "0", "2", "103"))
        + ":18000/",
        "apps": [
            {
                "endpoints": [
                    {},
                    {
                        "url": "https://"
                        + ".".join(("192", "0", "2", "103"))
                        + ":8501/"
                    },
                ]
            },
            {
                "endpoints": [
                    {},
                    {
                        "url": "https://"
                        + ".".join(("192", "0", "2", "103"))
                        + ":28501/"
                    },
                ]
            },
        ],
    },
    indent=2,
)
SAIL_ZIP = "py4j-" + ".".join(("0", "10", "9", "9")) + "-src.zip"
SAIL_EXAMPLE = (
    "COPY --from=spark /opt/spark/python/lib/pyspark.zip "
    "/opt/spark/python/lib/" + SAIL_ZIP + " /opt/spark-python/\n"
    "    PYTHONPATH=/opt/lakehouse:/opt/spark-python/pyspark.zip:"
    "/opt/spark-python/" + SAIL_ZIP + "\n"
)


class PublicationChecks(unittest.TestCase):
    """実際の機密値を含めず、漏えい検出を試す。"""

    def test_exact_fedora_rpm_versions_do_not_allow_real_addresses(self):
        """公開された固定版だけを区別し、近接する別アドレスは拒否する。"""
        unrelated_ip = ".".join(("198", "51", "100", "99"))
        for path in (
            "infra/cdc-infrastructure/connect.Dockerfile",
            "infra/cdc-infrastructure/fedora-rpms.lock",
        ):
            source = (ROOT / path).read_text(encoding="utf-8")
            approved = next(
                line
                for line in source.splitlines()
                if ".".join(("25", "0", "5", "1", "2")) in line
            )

            def has_ip(candidate, filename=path):
                return any(
                    item.rule == "concrete-ipv4-address"
                    for item in MODULE.scan_text(filename, candidate, (), ())
                )

            self.assertFalse(has_ip(approved))
            self.assertTrue(has_ip(approved + "\n" + unrelated_ip))
            self.assertTrue(has_ip(approved + " # " + unrelated_ip))
            self.assertTrue(has_ip(approved, "unrelated.txt"))

    def test_historical_fedora_version_is_not_allowed_in_the_tree(self):
        """旧固定上流の版は既出のGit履歴でだけ許可する。"""
        path = "infra/cdc-infrastructure/fedora-rpms.lock"
        old = ".".join(("25", "0", "5", "0", "8")) + "-3.1.fc44"
        new = ".".join(("25", "0", "5", "1", "2")) + "-1.1.fc44"
        active = ".".join(("25", "0", "4", "1", "1")) + "-1.1.fc44"
        historical = f"java-25-openjdk|1|{old}|{new}"
        current = f"java-25-openjdk|1|{active}|{new}"
        self.assertTrue(MODULE.scan_text(path, historical, (), ()))
        self.assertFalse(
            MODULE.scan_text(path, historical, (), (), history=True)
        )
        self.assertFalse(MODULE.scan_text(path, current, (), ()))
        wrong = current.replace("-1.1.fc44|", "-9.1.fc44|")
        self.assertTrue(MODULE.scan_text(path, wrong, (), ()))

    def test_cdc_infra_exact_public_jvm_token_is_not_a_global_ip_exception(
        self,
    ):
        """公開タグ以外・同行に追加した合成IP・異なる配置を検出する。"""
        name = "infra/cdc-infrastructure/kafka.Dockerfile"
        line = (ROOT / name).read_text().splitlines()[1]
        self.assertTrue(line.startswith("FROM eclipse-temurin:"))
        self.assertFalse(MODULE.scan_text(name, line, [], []))
        old_path = "infra/cdc-stage3/kafka.Dockerfile"
        self.assertTrue(MODULE.scan_text(old_path, line, [], []))
        self.assertFalse(
            MODULE.scan_text(old_path, line, [], [], history=True)
        )
        synthetic_ip = ".".join(("198", "51", "100", "7"))
        self.assertTrue(
            MODULE.scan_text(
                old_path, line + " #" + synthetic_ip, [], [], history=True
            )
        )
        candidates = (
            (name, line + " #" + synthetic_ip),
            (name, line + "\n# " + synthetic_ip),
            (name, line.replace(" AS jre", " AS other")),
            ("unrelated/Dockerfile", line),
            (
                name,
                line.replace("eclipse-temurin:", "example.invalid/runtime:"),
            ),
        )
        for path, source in candidates:
            with self.subTest(path=path):
                self.assertTrue(
                    any(
                        item.rule == "concrete-ipv4-address"
                        for item in MODULE.scan_text(path, source, [], [])
                    )
                )

    def inspect(self, root, *options):
        """CIと同じ公開CLIを使い、値を含まない診断を取得する。"""
        return subprocess.run(
            [sys.executable, str(CHECKER), "--root", str(root), *options],
            capture_output=True,
            text=True,
            check=False,
        )

    def commit(self, root, message):
        """明示的な試験用メタデータで、ローカルに合成コミットだけを作る。"""
        subprocess.run(
            ["git", "-C", str(root), "add", "--all"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=SourceTest",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-m",
                message,
            ],
            check=True,
            capture_output=True,
        )

    def test_netrc_password_is_scanned_without_printing_values(self):
        """ミラー資格情報のパスワードだけを非公開の照合対象とする。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "checkout"
            root.mkdir()
            settings = Path(tmp) / "private"
            settings.mkdir()
            target = settings / "python-index.netrc"
            password = "example-value-" + "p" * 22
            target.write_text(
                "machine packages.example.invalid login sync-bot "
                f"password {password}\n"
            )
            args = argparse.Namespace(deny_file=None, secret_dir=settings)
            terms, secrets = MODULE.private_inputs(args, root)
            self.assertEqual(terms, set())
            self.assertEqual(secrets, {password})
            self.assertIsNotNone(MODULE.path_rule("ops/python-index.netrc"))

    def test_catalog_examples_are_path_and_value_scoped(self):
        """固定JSON leafだけ許可し、未知欄・実IP・構文不正は拒否。"""
        name = "infra/app_portal/site/catalog.example.json"
        source = CATALOG_EXAMPLE
        self.assertEqual(MODULE.scan_text(name, source, set(), set()), [])
        document = json.loads(source)
        host = ".".join(("203", "0", "113", "71"))
        cases = [
            ("other.json", source),
            (name, source[:-2]),
            (name, source.replace(document["lan_host"], host)),
            (name, '{"unknown": ' + json.dumps(document["lan_host"]) + "}"),
            (name, source.replace('"lan_host":', '"unknown":')),
            (name, '{"lan_host": "x",' + source.lstrip()[1:]),
        ]
        document["unknown"] = host
        cases.append((name, json.dumps(document)))  # 同じ行の別IPを維持
        for path, text in cases:
            with self.subTest(path=path, text=text[:20]):
                rules = {
                    item.rule
                    for item in MODULE.scan_text(path, text, set(), set())
                }
                self.assertIn("concrete-ipv4-address", rules)
        value = json.loads(source)["lan_host"]
        rules = {
            item.rule
            for item in MODULE.scan_text(name, source, {value}, {value})
        }
        self.assertIn("private-deny-term", rules)
        self.assertIn("private-credential-value", rules)

    def test_sail_zip_is_not_a_generic_version_exception(self):
        """既知COPY/ENVだけ許可し、同一行IPや未知版・他pathは拒否。"""
        name = "infra/sail/Dockerfile"
        source = SAIL_EXAMPLE
        self.assertEqual(MODULE.scan_text(name, source, set(), set()), [])
        host = ".".join(("203", "0", "113", "71"))
        version = ".".join(("0", "10", "9", "9"))
        cases = [
            ("other/Dockerfile", source),
            (name, source.replace(version, host)),
            (name, source.replace("-src.zip", "-src.zip " + host)),
            (name, "RUN echo " + version),
        ]
        for path, text in cases:
            with self.subTest(path=path):
                self.assertIn(
                    "concrete-ipv4-address",
                    {
                        item.rule
                        for item in MODULE.scan_text(path, text, set(), set())
                    },
                )
        rules = {
            item.rule
            for item in MODULE.scan_text(name, source, {version}, {version})
        }
        self.assertIn("private-deny-term", rules)
        self.assertIn("private-credential-value", rules)

    def test_example_history_uses_the_same_narrow_ip_policy(self):
        """削除済み履歴にも例外範囲とIP拒否が同じように適用される。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(
                ["git", "init", str(root)], check=True, capture_output=True
            )
            name = "infra/app_portal/site/catalog.example.json"
            target = root / name
            target.parent.mkdir(parents=True)
            source = CATALOG_EXAMPLE
            target.write_text(source)
            self.commit(root, "synthetic example")
            self.assertEqual(self.inspect(root, "--history").returncode, 0)
            document = json.loads(source)
            document["unknown"] = ".".join(("203", "0", "113", "71"))
            target.write_text(json.dumps(document))
            self.commit(root, "synthetic rejection")
            target.write_text(source)
            self.commit(root, "restore example")
            result = self.inspect(root, "--history")
            self.assertEqual(result.returncode, 1)
            self.assertIn("history:", result.stdout)
            self.assertIn("concrete-ipv4-address", result.stdout)

    def test_network_constants_and_hosts_are_distinct(self):
        """文書化した範囲は許可し、範囲外の具体的なホストを拒否する。"""
        self.assertTrue(MODULE.permitted_ip("127.0.0.1"))
        self.assertTrue(MODULE.permitted_ip("0.0.0.0"))
        self.assertTrue(MODULE.permitted_ip("172.30.0.0/16"))
        shared = ".".join(["100", "64", "0", "0"])
        self.assertTrue(MODULE.permitted_ip(shared + "/10"))
        self.assertFalse(MODULE.permitted_ip(shared + "/32"))
        host = ".".join(["203", "0", "113", "71"])
        self.assertFalse(MODULE.permitted_ip(host))
        self.assertFalse(MODULE.permitted_ip(host + "/32"))

    def test_preflight_reserved_addresses_only_in_route_fixture(self):
        """RFC 5737の固定fixtureだけを認め、他の途中値・実IPも検査する。"""
        reserved = ".".join(("198", "51", "100", "0")) + "/24"
        other = ".".join(("198", "51", "100", "5"))
        text = f'{{"dst": "{reserved}"}}'
        self.assertEqual(
            MODULE.scan_text("tests/test_preflight.py", text, (), ()), []
        )
        for name, data in (
            ("production.txt", text),
            ("tests/test_preflight.py", f'{{"dst": "{other}"}}'),
        ):
            self.assertEqual(
                [hit.rule for hit in MODULE.scan_text(name, data, (), ())],
                ["concrete-ipv4-address"],
            )

    def test_svg_geometry_decimal_sequences_are_not_addresses(self):
        """他形式の検査を維持しつつ、圧縮表記のSVG数値を許可する。"""
        host = ".".join(["203", "0", "113", "71"])
        text = (
            '<svg xmlns="http://www.w3.org/2000/svg"\n'
            ' viewBox="' + host + ' 0"><title>合成の図形</title>\n'
            '<path d="M ' + host + ' 0"/>\n'
            '<polygon points="' + host + ' 0"/>\n'
            '<g transform="matrix(' + host + ' 0 0 0)"/>\n'
            "</svg>"
        )
        self.assertEqual(
            MODULE.scan_text("fixture.svg", text, set(), set()), []
        )
        findings = MODULE.scan_text("fixture.txt", text, set(), set())
        self.assertIn(
            "concrete-ipv4-address", {item.rule for item in findings}
        )

    def test_svg_links_text_and_non_geometry_keep_address_detection(self):
        """実際の図形属性だけを除去し、リンク、文字列、コメントは保持する。"""
        host = ".".join(["203", "0", "113", "71"])
        fragments = [
            '<a href="http://' + host + '/"/>',
            "<title>" + host + "</title>",
            "<text>" + host + "</text>",
            '<g data-note="' + host + '"/>',
            '<!-- <path d="M ' + host + ' 0"/> -->',
            '<![CDATA[<path d="M ' + host + ' 0"/>]]>',
            '<other:path xmlns:other="urn:example" d="M ' + host + ' 0"/>',
        ]
        for fragment in fragments:
            with self.subTest(fragment=fragment.split()[0]):
                text = (
                    '<svg xmlns="http://www.w3.org/2000/svg">\n'
                    '<path d="M ' + host + ' 0"/>\n' + fragment + "\n</svg>"
                )
                findings = MODULE.scan_text("fixture.svg", text, set(), set())
                ips = [
                    item
                    for item in findings
                    if item.rule == "concrete-ipv4-address"
                ]
                self.assertEqual([item.line for item in ips], [3])
        unmasked = [
            '<svg><path d="M ' + host + ' 0">',
            '<!DOCTYPE svg><svg><path d="M ' + host + ' 0"/></svg>',
        ]
        for text in unmasked:
            self.assertIn(
                "concrete-ipv4-address",
                {
                    item.rule
                    for item in MODULE.scan_text(
                        "fixture.svg", text, set(), set()
                    )
                },
            )

    def test_svg_geometry_keeps_full_secret_and_deny_checks(self):
        """元の図形属性に認証情報、拒否対象の語句、トークンがあるか調べる。"""
        secret = "123456789" * 3
        denied = ".".join(["203", "0", "113", "71"])
        token = "ghp_" + "A" * 36
        text = (
            '<svg><path d="M ' + denied + " 0 " + secret + ' 0"/>'
            '<path d="M0 0 ' + token + '"/></svg>'
        )
        findings = MODULE.scan_text("fixture.svg", text, {denied}, {secret})
        rules = {item.rule for item in findings}
        self.assertIn("private-deny-term", rules)
        self.assertIn("private-credential-value", rules)
        self.assertIn("github-token", rules)
        self.assertNotIn("concrete-ipv4-address", rules)

    def test_tokens_home_paths_and_private_artifacts(self):
        """合成した内容を表示せず、ポリシー違反を見つける。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token = "ghp_" + "A" * 36
            home = "/" + "home" + "/" + "example_account" + "/private"
            header = "-----BEGIN " + "RSA PRIVATE " + "KEY-----"
            (root / "bad.txt").write_text(
                token + "\n" + home + "\n" + header + "\n"
            )
            (root / ".env").write_text("PASSWORD=synthetic-test-value\n")
            (root / ("leak-" + token + ".txt")).write_text("Public text.")
            result = self.inspect(root)
            self.assertEqual(result.returncode, 1)
            self.assertIn("github-token", result.stdout)
            self.assertIn("private-key", result.stdout)
            self.assertIn("personal-home-path", result.stdout)
            self.assertIn("private-env-file", result.stdout)
            self.assertNotIn(token, result.stdout + result.stderr)
            self.assertNotIn(home, result.stdout + result.stderr)

    def test_only_exact_empty_ca_placeholder_is_allowed(self):
        """唯一許可した0バイトの例を除き、PEMパスを拒否する。"""
        allowed = "infra/proxy/empty-ca.pem"
        self.assertEqual(
            MODULE.scan_blob(allowed, b"", set(), set(), set()), []
        )
        names = [
            "other.pem",
            "infra/proxy/other.pem",
            "infra/proxy/empty-ca.PEM",
            "infra/proxy/nested/empty-ca.pem",
            "infra/proxy/./empty-ca.pem",
        ]
        for name in names:
            with self.subTest(name=name):
                findings = MODULE.scan_blob(name, b"", set(), set(), set())
                self.assertIn(
                    "private-or-runtime-file", {item.rule for item in findings}
                )

    def test_placeholder_must_be_zero_bytes_and_keeps_content_checks(self):
        """空白、BOMや機密値を検出したら、そのファイルを拒否する。"""
        name = "infra/proxy/empty-ca.pem"
        token = "ghp_" + "C" * 36
        header = "-----BEGIN " + "RSA PRIVATE " + "KEY-----"
        contents = [b"\n", b"\xef\xbb\xbf", b"public certificate"]
        contents.append((header + "\n" + token).encode())
        for content in contents:
            with self.subTest(size=len(content)):
                findings = MODULE.scan_blob(name, content, set(), set(), set())
                self.assertIn(
                    "private-or-runtime-file", {item.rule for item in findings}
                )
        findings = MODULE.scan_blob(name, contents[-1], set(), set(), set())
        self.assertIn("private-key", {item.rule for item in findings})
        self.assertIn("github-token", {item.rule for item in findings})

    def test_placeholder_staged_and_working_contents_are_both_checked(self):
        """作業中とステージ済みのどちらの変更も、もう一方で隠れない。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            path = root / "infra/proxy/empty-ca.pem"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"")
            self.commit(root, "Add synthetic empty placeholder")
            self.assertEqual(self.inspect(root).returncode, 0)
            path.write_text("not empty")
            result = self.inspect(root)
            self.assertEqual(result.returncode, 1)
            subprocess.run(
                ["git", "-C", str(root), "add", "--all"], check=True
            )
            path.write_bytes(b"")
            result = self.inspect(root)
            self.assertEqual(result.returncode, 1)
            self.assertIn("private-or-runtime-file", result.stdout)

    def test_placeholder_and_other_pem_history_keep_rejections(self):
        """空の履歴を許可し、削除済みの非空PEMや別のPEMを拒否する。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            path = root / "infra/proxy/empty-ca.pem"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"")
            self.commit(root, "Add synthetic empty placeholder")
            self.assertEqual(self.inspect(root, "--history").returncode, 0)
            token = "ghp_" + "D" * 36
            path.write_text(token)
            other = root / "other.pem"
            other.write_bytes(b"")
            self.commit(root, "Synthetic forbidden historical PEM files")
            path.write_bytes(b"")
            other.unlink()
            self.commit(root, "Restore empty placeholder and remove other")
            self.assertEqual(self.inspect(root).returncode, 0)
            result = self.inspect(root, "--history")
            self.assertEqual(result.returncode, 1)
            self.assertIn("history:", result.stdout)
            self.assertIn(":infra/proxy/empty-ca.pem", result.stdout)
            self.assertIn(":other.pem", result.stdout)
            self.assertIn("github-token", result.stdout)
            self.assertNotIn(token, result.stdout + result.stderr)

    def test_external_deny_terms_and_credentials_stay_out_of_output(self):
        """非公開の入力は外部から読み、検出ルール名だけを返す。"""
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "source"
            root.mkdir()
            private = parent / "credentials"
            private.mkdir()
            term = "synthetic" + "-" + "machine"
            password = "Unpublished" + "9" * 24
            deny = parent / "deny.txt"
            deny.write_text(term + "\n")
            (private / "service.json").write_text(
                '{"password": "' + password + '"}'
            )
            (root / "notes.txt").write_text(term + "\n" + password)
            result = self.inspect(
                root,
                "--deny-file",
                str(deny),
                "--secret-dir",
                str(private),
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("private-deny-term", result.stdout)
            self.assertIn("private-credential-value", result.stdout)
            self.assertNotIn(term, result.stdout + result.stderr)
            self.assertNotIn(password, result.stdout + result.stderr)
            result = self.inspect(root, "--deny-file", str(root / "notes.txt"))
            self.assertEqual(result.returncode, 2)

    def test_private_scripts_are_not_parsed_as_env_assignments(self):
        """実際の環境変数の秘密値を検出し、シェルの比較式は除外する。"""
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            root = parent / "source"
            root.mkdir()
            private = parent / "private"
            private.mkdir()
            command = 'test "$$API_KEY" != "$$READ_ONLY_API_KEY";'
            (private / "script.sh").write_text(command + "\n")
            (root / "example.sh").write_text(command + "\n")
            result = self.inspect(root, "--secret-dir", str(private))
            self.assertEqual(result.returncode, 0, result.stdout)
            secret = "SyntheticCredential" + "7" * 24
            (private / "site.env").write_text("API_KEY=" + secret + "\n")
            (root / "leaked.txt").write_text(secret)
            result = self.inspect(root, "--secret-dir", str(private))
            self.assertEqual(result.returncode, 1)
            self.assertIn("private-credential-value", result.stdout)
            self.assertNotIn(secret, result.stdout + result.stderr)

    def test_deleted_history_and_staged_content_are_checked(self):
        """削除済みの漏えいと、ステージにだけ残る漏えいを検出する。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            token = "ghp_" + "B" * 36
            path = root / "past.txt"
            path.write_text(token)
            self.commit(root, "Synthetic original")
            path.unlink()
            (root / "README.md").write_text("Public source.\n")
            self.commit(root, "Remove synthetic old file")
            self.assertEqual(self.inspect(root).returncode, 0)
            result = self.inspect(root, "--history")
            self.assertEqual(result.returncode, 1)
            self.assertIn("history:", result.stdout)
            self.assertNotIn(token, result.stdout + result.stderr)
            path.write_text(token)
            subprocess.run(
                ["git", "-C", str(root), "add", "past.txt"], check=True
            )
            path.write_text("Clean worktree contents.\n")
            self.assertEqual(self.inspect(root).returncode, 1)

    def test_binary_files_need_an_explicit_png_allowlist(self):
        """画像拡張子を使っていても、未確認のバイナリ入力は拒否する。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            self.assertEqual(self.inspect(root).returncode, 1)
            result = self.inspect(root, "--allow-png", "fixture.png")
            self.assertEqual(result.returncode, 0)

    def test_reviewed_png_rejects_same_path_replacement(self):
        """確認済みPNGは、同名で差し替えても署名だけでは通過しない。"""
        path = "docs/native/images/data-browser-demo.png"
        reviewed = (ROOT / path).read_bytes()
        self.assertEqual(
            MODULE.scan_blob(path, reviewed, set(), set(), set()), []
        )
        changed = MODULE.scan_blob(
            path, reviewed + b"changed", {path}, set(), set()
        )
        self.assertEqual(
            [finding.rule for finding in changed], ["reviewed-png-changed"]
        )


if __name__ == "__main__":
    unittest.main()
