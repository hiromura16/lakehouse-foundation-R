"""Foundation R専用UIの設定境界を検査する。"""

import contextlib
import io
import ipaddress
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import cdc_ui, cdc_ui_scan
from scripts.cdc_namespace_config import DEFAULT_NAMESPACE, LEGACY_NAMESPACE


class PrivateCredentialsTest(unittest.TestCase):
    """Git外の資格情報生成と起動前検査を確認する。"""

    def setUp(self):
        """使い捨て設定先に、実際の資格情報を持ち込まずに初期化する。"""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "auth"
        cdc_ui.initialize(self.directory)
        self.credential = self.directory / cdc_ui.AUTH_FILE

    def test_permissions_and_no_overwrite(self):
        """再初期化を拒否し、元ファイルの値と権限を維持する。"""
        previous = self.credential.read_bytes()
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.credential.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            cdc_ui.initialize(self.directory)
        self.assertEqual(self.credential.read_bytes(), previous)

    def test_world_readable_and_link_rejected(self):
        """権限が広いファイルや代替リンクは使わない。"""
        self.credential.chmod(0o644)
        with self.assertRaises(ValueError):
            cdc_ui.compose_environment(self.directory, {})
        old = self.credential.with_name("old")
        self.credential.rename(old)
        self.credential.symlink_to(old)
        with self.assertRaises(ValueError):
            cdc_ui.compose_environment(self.directory, {})

    def test_git_tree_rejected_without_write(self):
        """リポジトリ内部への資格情報生成を拒否する。"""
        self.directory.joinpath(".git").touch()
        with self.assertRaises(ValueError):
            cdc_ui.initialize(self.directory / "nested")
        self.assertFalse((self.directory / "nested").exists())

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    def test_binding_proxy_and_no_credential_in_env(self):
        """LAN設定を明示でき、プロキシ除外と秘密情報を分離する。"""
        env = cdc_ui.compose_environment(
            self.directory,
            {
                "LAKEHOUSE_BIND_IP": "0.0.0.0",
                "NO_PROXY": "first.example, localhost",
                "no_proxy": "second.example,cdc-broker",
            },
        )
        self.assertEqual(env["LAKEHOUSE_BIND_IP"], "0.0.0.0")
        self.assertEqual(env["CDC_UI_PORT"], "18513")
        self.assertEqual(
            env["CDC_UI_NO_PROXY"],
            "first.example, localhost,127.0.0.1,cdc-broker,cdc-ui",
        )
        self.assertEqual(
            env["CDC_UI_NO_PROXY_LOWER"],
            "second.example,cdc-broker,localhost,127.0.0.1,cdc-ui",
        )
        self.assertNotIn(
            self.credential.read_text().splitlines()[1].split("=", 1)[1],
            repr(env),
        )

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    def test_override_lines_fail_closed(self):
        """認証ファイルによるクラスタ設定上書きを許さない。"""
        with self.credential.open("a", encoding="ascii") as stream:
            stream.write("dynamic.config.enabled=true\n")
        with self.assertRaises(ValueError):
            cdc_ui.compose_environment(self.directory, {})

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    @patch("scripts.cdc_ui.subprocess.run")
    def test_stop_is_scoped(self, run):
        """停止は専用ファイルと専用プロジェクトのみを対象とする。"""
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertEqual(
            cdc_ui.main(["stop", "--directory", str(self.directory)]),
            0,
        )
        command = run.call_args.args[0]
        self.assertIn("foundation-r-cdc-ui", command)
        self.assertTrue(command[-2].endswith("/poc/compose.cdc.ui.yaml"))
        self.assertEqual(command[-1], "down")

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    @patch("scripts.cdc_ui.subprocess.run")
    def test_read_only_stop_does_not_target_operator(self, run):
        """同じbrokerを読む二つのUIで停止対象を混ぜない。"""
        run.return_value = subprocess.CompletedProcess([], 0)
        self.assertEqual(
            cdc_ui.main(
                ["stop", "--read-only", "--directory", str(self.directory)]
            ),
            0,
        )
        command = run.call_args.args[0]
        self.assertIn("foundation-r-cdc-ui-read-only", command)
        self.assertNotIn("foundation-r-cdc-ui", command)
        self.assertEqual(command[-1], "down")

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    def test_access_policy_ignores_inherited_override(self):
        """環境変数だけで対応モードやbind側のルールを変更できない。"""
        inherited = {
            "CDC_UI_READ_ONLY": "true",
            "CDC_UI_METHOD_POLICY_FILE": "/tmp/wrong",
        }
        operator = cdc_ui.compose_environment(self.directory, inherited)
        self.assertEqual(operator["CDC_UI_READ_ONLY"], "false")
        self.assertTrue(
            operator["CDC_UI_METHOD_POLICY_FILE"].endswith(
                "ingress-operator.conf"
            )
        )
        readonly = cdc_ui.compose_environment(
            self.directory, inherited, read_only=True
        )
        self.assertEqual(readonly["CDC_UI_READ_ONLY"], "true")
        self.assertTrue(
            readonly["CDC_UI_METHOD_POLICY_FILE"].endswith(
                "ingress-read-only.conf"
            )
        )

    @patch("scripts.cdc_ui.subprocess.run")
    def test_unknown_mode_and_missing_auth_refuse_compose(self, run):
        """未知の選択肢と認証ファイル不在はDocker起動前に拒否する。"""
        for args in (
            ["--mode", "unknown"],
            ["--read-onl"],
            ["--read-only"],
            [],
        ):
            with (
                self.subTest(args=args),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as exited:
                    cdc_ui.main(
                        [
                            "--directory",
                            str(self.directory / "missing"),
                            *args,
                            "check",
                        ]
                    )
                self.assertEqual(exited.exception.code, 2)
        run.assert_not_called()

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    def test_both_modes_preserve_new_and_legacy_broker_target(self):
        """モードとは独立に、明示されたbrokerとネットワークだけを使用する。"""
        for namespace in (DEFAULT_NAMESPACE, LEGACY_NAMESPACE):
            for read_only in (False, True):
                with self.subTest(
                    namespace=namespace.compose_project, read_only=read_only
                ):
                    env = cdc_ui.compose_environment(
                        self.directory, {}, namespace, read_only=read_only
                    )
                    self.assertEqual(
                        env["CDC_UI_BROKER_BOOTSTRAP"], namespace.bootstrap
                    )
                    self.assertEqual(
                        env["CDC_UI_BROKER_NETWORK"],
                        namespace.resource_prefix + "_broker",
                    )


class RuntimePolicyTest(unittest.TestCase):
    """起動時の承認照合と、証跡を読まない動作を固定する。"""

    def test_record_changes_fail_closed(self):
        """失効・他環境・ダイジェスト改変・例外拡張は起動を拒否する。"""
        changes = (
            ((), "approval", "revoked"),
            ((), "scope", "production"),
            ((), "image", cdc_ui_scan.IMAGE.replace("c27b", "d27b")),
            ((), "platform", "linux/arm64"),
            ((), "index", "wrong"),
            ((), "excepted_cves", ["CVE-extra"]),
            (("ingress",), "image", cdc_ui_scan.INGRESS_IMAGE + "0"),
            (("ingress",), "config", "wrong"),
            (("ingress",), "severity", "CRITICAL"),
            (("ingress",), "excepted_rows", []),
            (("ingress", "source"), "id", "nvd"),
        )
        for path, key, value in changes:
            with (
                self.subTest(path=path, key=key),
                tempfile.TemporaryDirectory() as temp,
            ):
                candidate = Path(temp) / "lock.json"
                record = cdc_ui.runtime_record()
                target = record
                for part in path:
                    target = target[part]
                target[key] = value
                candidate.write_text(json.dumps(record))
                with patch.object(cdc_ui, "IMAGE_LOCK", candidate):
                    with self.assertRaises(cdc_ui.ImageNotApproved):
                        cdc_ui.selected_image("up", isolated_poc=True)
                    self.assertEqual(
                        cdc_ui.selected_image("stop"), cdc_ui_scan.IMAGE
                    )

    def test_no_record_or_no_isolation_refuses_up(self):
        """承認がなくても停止できるが、承認と隔離宣言なしでは起動しない。"""
        with self.assertRaises(cdc_ui.ImageNotApproved):
            cdc_ui.selected_image("up")
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing.json"
            with patch.object(cdc_ui, "IMAGE_LOCK", missing):
                with self.assertRaises(cdc_ui.ImageNotApproved):
                    cdc_ui.selected_image("up", isolated_poc=True)
                self.assertEqual(
                    cdc_ui.selected_image("ps"), cdc_ui_scan.IMAGE
                )

    def test_effective_images_and_platform(self):
        """実Composeの両イメージ固定、不明な追加サービスを照合する。"""
        services = {
            "cdc-ui": {"image": cdc_ui_scan.IMAGE, "platform": "linux/amd64"},
            "cdc-ui-ingress": {
                "image": cdc_ui_scan.INGRESS_IMAGE,
                "platform": "linux/amd64",
            },
        }
        cdc_ui.validate_runtime_images({"services": services})
        for service in services:
            for key, value in (
                ("image", "unapproved"),
                ("platform", "linux/arm64"),
            ):
                with self.subTest(service=service, key=key):
                    modified = {
                        name: entry.copy() for name, entry in services.items()
                    }
                    modified[service][key] = value
                    with self.assertRaises(cdc_ui.ImageNotApproved):
                        cdc_ui.validate_runtime_images({"services": modified})
        with self.assertRaises(cdc_ui.ImageNotApproved):
            cdc_ui.validate_runtime_images(
                {"services": {**services, "unapproved": {}}}
            )

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    @unittest.skipUnless(shutil.which("docker"), "Docker CLIがない")
    def test_read_only_effective_model_rejects_drift(self):
        """Composeを実展開し、両方の書込み拒否を起動時に照合する。"""
        command = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            str(cdc_ui.REPOSITORY / "poc/compose.cdc.ui.yaml"),
            "config",
            "--format",
            "json",
        ]
        with tempfile.TemporaryDirectory() as temp:
            auth = Path(temp) / "auth"
            cdc_ui.initialize(auth)
            env = cdc_ui.compose_environment(
                auth, {"PATH": os.environ["PATH"]}, read_only=True
            )
            env["CDC_UI_IMAGE"] = cdc_ui_scan.IMAGE
            result = subprocess.run(
                command, env=env, capture_output=True, check=True, timeout=20
            )
        model = json.loads(result.stdout)
        cdc_ui.validate_runtime_images(model)
        cdc_ui.validate_read_only_access(model)
        settings = model["services"]["cdc-ui"]["environment"]
        (mount,) = [
            item
            for item in model["services"]["cdc-ui-ingress"]["volumes"]
            if item["target"] == cdc_ui.METHOD_POLICY_TARGET
        ]
        for container, key, value in (
            (settings, "KAFKA_CLUSTERS_0_READONLY", "false"),
            (settings, "MCP_ENABLED", "true"),
            (settings, "DYNAMIC_CONFIG_ENABLED", "true"),
            (mount, "source", str(cdc_ui.method_policy_path(read_only=False))),
            (mount, "read_only", False),
        ):
            original = container[key]
            with self.subTest(key=key):
                container[key] = value
                with self.assertRaises(cdc_ui.ImageNotApproved):
                    cdc_ui.validate_read_only_access(model)
            container[key] = original

    def test_public_address_rejected(self):
        """明示した公開先は拒否し、従来の隔離LAN指定は維持する。"""
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
            cdc_ui.validate_poc_bind(str(ipaddress.IPv4Network(net)[1]))
        for bind in ("127.0.0.1", "0.0.0.0"):
            cdc_ui.validate_poc_bind(bind)
        # 合成の分類テスト。接続先・ホストの実アドレスを埋め込まない。
        documentation = ipaddress.IPv4Address(bytes((192, 0, 2, 1)))
        multicast = ipaddress.IPv4Address(bytes((224, 0, 0, 1)))
        for bind in (documentation, multicast):
            with self.assertRaises(cdc_ui.ImageNotApproved):
                cdc_ui.validate_poc_bind(str(bind))

    @unittest.skipIf(os.getuid() == 0, "実行者が非rootの場合を対象とする")
    @unittest.skipUnless(shutil.which("docker"), "Docker CLIがない")
    def test_runtime_entrypoint_without_scan(self):
        """実Compose configの後、検査JSONなしでup引数へ進む。"""
        run = subprocess.run
        version = run(
            ["docker", "compose", "version"], capture_output=True, check=False
        )
        if version.returncode:
            self.skipTest("Docker Composeプラグインがない")
        calls = []

        def config_only(command, **kwargs):
            """Composeの設定検査だけ実行し、Docker起動は代理する。"""
            calls.append(command)
            if "config" in command:
                return run(command, **kwargs)
            self.assertIn("up", command)
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temp:
            auth = Path(temp) / "auth"
            cdc_ui.initialize(auth)
            args = ["up", "--directory", str(auth), "--isolated-poc"]
            with patch(
                "scripts.cdc_ui.subprocess.run", side_effect=config_only
            ):
                self.assertEqual(cdc_ui.main(args), 0)
                compat = [
                    "--scan-report",
                    "/absent",
                    "--ingress-scan-report",
                    "/absent",
                ]
                self.assertEqual(cdc_ui.main(args + compat), 0)
        self.assertEqual(len(calls), 4)


class OverlayTest(unittest.TestCase):
    """Compose定義の公開境界と安全な既定設定を固定する。"""

    @patch("scripts.cdc_ui.json.loads")
    def test_candidate_does_not_run(self, load):
        """承認待ちの固定候補は起動処理に進めない。"""
        load.return_value = {
            "image": "ghcr.io/kafbat/kafka-ui:v0.0.1@sha256:" + "a" * 64,
            "platform": "linux/amd64",
            "approval": "blocked",
        }
        with self.assertRaises(cdc_ui.ImageNotApproved):
            cdc_ui.selected_image("up")

    def test_overlay_only_contains_ui(self):
        """KafkaまたはConnectを管理対象として定義しない。"""
        file = cdc_ui.REPOSITORY / "poc/compose.cdc.ui.yaml"
        configured = yaml.safe_load(file.read_text(encoding="utf-8"))
        self.assertEqual(
            set(configured["services"]), {"cdc-ui", "cdc-ui-ingress"}
        )
        self.assertEqual(configured["name"], "foundation-r-cdc-ui")
        networks = configured["networks"]
        self.assertEqual(
            networks["r_cdc_broker"],
            {
                "external": True,
                "name": "${CDC_UI_BROKER_NETWORK:-foundation-r-cdc_broker}",
            },
        )
        self.assertIs(networks["ui_edge"]["internal"], True)
        self.assertNotIn("internal", networks["ui_ingress"])
        self.assertNotIn("volumes", configured)
        service = configured["services"]["cdc-ui"]
        self.assertEqual(service["networks"], ["r_cdc_broker", "ui_edge"])
        self.assertEqual(service["platform"], "linux/amd64")
        self.assertTrue(service["image"].startswith("${CDC_UI_IMAGE:?"))
        self.assertRegex(
            cdc_ui.selected_image("check"), r"@sha256:[a-f0-9]{64}$"
        )
        self.assertNotIn("ports", service)
        ingress = configured["services"]["cdc-ui-ingress"]
        self.assertEqual(ingress["image"], cdc_ui_scan.INGRESS_IMAGE)
        self.assertEqual(ingress["networks"], ["ui_edge", "ui_ingress"])
        self.assertIs(ingress["read_only"], True)
        self.assertNotIn("environment", ingress)
        self.assertEqual(
            ingress["ports"],
            ["${LAKEHOUSE_BIND_IP:-127.0.0.1}:${CDC_UI_PORT:-18513}:8080"],
        )
        (mount,) = service["volumes"]
        self.assertIs(mount["read_only"], True)
        self.assertIs(mount["bind"]["create_host_path"], False)
        settings = service["environment"]
        self.assertEqual(settings["AUTH_TYPE"], "LOGIN_FORM")
        self.assertEqual(settings["DYNAMIC_CONFIG_ENABLED"], "false")
        self.assertEqual(settings["MCP_ENABLED"], "false")
        self.assertEqual(
            settings["MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE"], "health"
        )
        self.assertEqual(
            settings["KAFKA_CLUSTERS_0_READONLY"], "${CDC_UI_READ_ONLY:-false}"
        )
        self.assertEqual(
            settings["KAFKA_CLUSTERS_0_BOOTSTRAPSERVERS"],
            "${CDC_UI_BROKER_BOOTSTRAP:-cdc-broker:9092}",
        )
        self.assertNotIn("SPRING_SECURITY_USER_PASSWORD", settings)
        # Springの環境変数名はハイフンを除去してマッピングされる。
        self.assertEqual(
            settings["SERVER_REACTIVE_SESSION_COOKIE_SAMESITE"], "strict"
        )
        self.assertEqual(
            settings["SERVER_REACTIVE_SESSION_COOKIE_HTTPONLY"], "true"
        )
        self.assertNotIn("SERVER_REACTIVE_SESSION_COOKIE_SAME_SITE", settings)
        self.assertNotIn("SERVER_REACTIVE_SESSION_COOKIE_HTTP_ONLY", settings)

    def assert_healthcheck_argv(self, model):
        """URLやオプションを一つの文字列・リストとして解釈させない。"""
        for service in ("cdc-ui", "cdc-ui-ingress"):
            with self.subTest(service=service):
                self.assertEqual(
                    model["services"][service]["healthcheck"]["test"],
                    [
                        "CMD",
                        "wget",
                        "-Y",
                        "off",
                        "-q",
                        "-O",
                        "/dev/null",
                        "http://127.0.0.1:8080/actuator/health",
                    ],
                )

    def test_healthcheck_source_argv(self):
        """YAMLパーサーで全引数が文字列8個になる。"""
        path = cdc_ui.REPOSITORY / "poc/compose.cdc.ui.yaml"
        self.assert_healthcheck_argv(yaml.safe_load(path.read_text("utf-8")))

    @unittest.skipUnless(shutil.which("docker"), "Docker CLIがない")
    def test_healthcheck_compose_argv(self):
        """Dockerデーモンなしの実Compose configで全引数を確認する。"""
        version = subprocess.run(
            ["docker", "compose", "version"], capture_output=True, check=False
        )
        if version.returncode:
            self.skipTest("Docker Composeプラグインがない")
        with tempfile.TemporaryDirectory() as temp:
            docker = subprocess.run(
                [
                    "docker",
                    "compose",
                    "--env-file",
                    "/dev/null",
                    "-f",
                    str(cdc_ui.REPOSITORY / "poc/compose.cdc.ui.yaml"),
                    "config",
                    "--format",
                    "json",
                ],
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": temp,
                    "CDC_UI_IMAGE": cdc_ui.selected_image("check"),
                    "CDC_UI_UID": "1000",
                    "CDC_UI_GID": "1000",
                    "CDC_UI_AUTH_FILE": str(Path(temp) / "render-only"),
                    "CDC_UI_NO_PROXY": "localhost",
                    "CDC_UI_NO_PROXY_LOWER": "localhost",
                },
                capture_output=True,
                check=True,
                timeout=20,
            )
        self.assert_healthcheck_argv(json.loads(docker.stdout))
