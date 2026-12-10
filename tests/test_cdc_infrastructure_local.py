"""短期PoCモードの承認・拒否を合成入力で照合する。"""

import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cdc_infrastructure as stage  # noqa: E402
import cdc_infrastructure_local as local  # noqa: E402

HEAD = "badef0" * 6 + "1234"
IDENT = "a" * 64
JAVA_VERSION = ".".join(("21", "0", "13", "1"))
JAVA = (
    f'openjdk version "{JAVA_VERSION}"\n'
    f"OpenJDK Runtime Environment Temurin-{JAVA_VERSION}+2 "
    f"(build {JAVA_VERSION}+2)\n"
)
IDS = {
    "KAFKA_IMAGE": "sha256:" + "b" * 64,
    "CONNECT_IMAGE": "sha256:" + "c" * 64,
}


def values():
    """実サービスへ接続しない最小のCLI入力。"""
    return {
        **{
            key: "foundation-r-cdc-infra-"
            f"{key.split('_')[0].lower()}:main-{HEAD[:12]}"
            for key in IDS
        },
        "SQL_DATABASE": "synthetic",
        "SQL_HOST": "sql.example.invalid",
    }


def archive_for_classes(root, files):
    """プラグインクラス名だけを持つ合成JAR群をtarで包む。"""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        directory = tarfile.TarInfo(root)
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        for name, entries in files.items():
            jar = io.BytesIO()
            with ZipFile(jar, "w") as zipped:
                for entry in entries:
                    zipped.writestr(entry, bytes.fromhex("cafebabe"))
            info = tarfile.TarInfo(root + "/" + name)
            info.size = len(jar.getvalue())
            archive.addfile(info, io.BytesIO(jar.getvalue()))
    raw.seek(0)
    return raw


class LocalProbeTest(unittest.TestCase):
    """デーモンとJAR検査の境界を合成応答でテストする。"""

    def test_exact_local_tags_only_and_no_ci(self):
        """他モードのイメージやCI証跡を使い回さない。"""
        good = values()
        self.assertEqual(
            set(stage.image_selection(good, {}, local_poc=True)), set(IDS)
        )
        for reference in (
            "foundation-r-cdc-infra-connect:latest",
            "foundation-r-cdc-infra-connect:candidate",
            "foundation-r-cdc-infra-connect:main-123",
            "example.invalid/" + good["CONNECT_IMAGE"],
            good["KAFKA_IMAGE"],
        ):
            with self.subTest(reference=reference):
                with self.assertRaisesRegex(
                    local.LocalImageError, "TAG_INVALID"
                ):
                    stage.image_selection(
                        dict(good, CONNECT_IMAGE=reference), {}, local_poc=True
                    )
        for env in (
            {"GITHUB_ACTIONS": "true"},
            {"CI": "true"},
            {"CDC_INFRA_CONNECT_CI_IMAGE_MANIFEST": ""},
        ):
            with self.subTest(env=env):
                with self.assertRaisesRegex(
                    local.LocalImageError, "MODE_CONFLICT"
                ):
                    stage.image_selection(good, env, local_poc=True)

    def test_requires_linux_amd64_local_identity(self):
        """pullやタグ名だけで承認しない。"""
        for platform in (("linux", "arm64"), ("windows", "amd64")):
            output = "\n".join(
                map(json.dumps, (IDS["CONNECT_IMAGE"], *platform))
            )
            with self.assertRaisesRegex(
                local.LocalImageError, "NOT_LINUX_AMD64"
            ):
                local.identify(Mock(return_value=(0, output, "")), "synthetic")
        with self.assertRaisesRegex(local.LocalImageError, "NOT_LINUX_AMD64"):
            local.identify(
                Mock(return_value=(1, "", "not found")), "synthetic"
            )

    def test_probe_does_not_start_without_sqlserver_class(self):
        """ファイル名だけが合う偽JARは起動前に拒否する。"""
        docker = Mock(side_effect=[(0, IDENT, ""), (0, "", "")])
        with self.assertRaisesRegex(
            local.LocalImageError, "SQLSERVER_PLUGIN_MISMATCH"
        ):
            local.verify_connect(
                docker,
                IDS["CONNECT_IMAGE"],
                stage.java_safe,
                Mock(return_value=False),
            )
        self.assertEqual(
            docker.call_args_list[-1], call(["rm", "-f", "-v", IDENT])
        )
        self.assertFalse(
            any(item.args[0][0] == "start" for item in docker.call_args_list)
        )

    def test_static_inventory_rejects_renamed_plugins(self):
        """別名を付けたOracle・ApicurioのJARもクラスから拒否する。"""
        for root, filename, plugin in (
            (
                "connect",
                "renamed.jar",
                "io/debezium/connector/oracle/Foo.class",
            ),
            ("external_libs", "renamed.bin", "io/apicurio/registry/Foo.class"),
        ):
            with self.subTest(root=root):
                raw = archive_for_classes(root, {filename: [plugin]})
                with self.assertRaisesRegex(
                    local.LocalImageError, "FORBIDDEN_PLUGIN"
                ):
                    local.plugin_tree(raw, root)

    def test_static_inventory_requires_actual_class_at_expected_path(self):
        """配布名だけの入力と実クラス付き合成JARを区別する。"""
        target = "debezium-connector-sqlserver/" + local.SQLSERVER_JAR
        raw = archive_for_classes("connect", {target: [local.SQLSERVER_CLASS]})
        self.assertTrue(local.plugin_tree(raw, "connect"))
        raw = archive_for_classes(
            "connect", {target: ["synthetic/Other.class"]}
        )
        with self.assertRaisesRegex(local.LocalImageError, "SQLSERVER_PLUGIN"):
            local.plugin_tree(raw, "connect")

    def test_runtime_probe_isolated_and_requires_temurin(self):
        """隔離オプションを固定し、Java銘柄・版の不一致や検査失敗を拒否する。"""
        for code, output, success in (
            (0, JAVA, True),
            (0, JAVA.replace("Temurin", "Other"), False),
            (0, JAVA.replace(JAVA_VERSION, "21.0.10"), False),
            (1, JAVA, False),
        ):
            docker = Mock(
                side_effect=[
                    (0, IDENT, ""),
                    (code, "", output),
                    (0, "", ""),
                ]
            )
            inspect = Mock(side_effect=[True, False])
            if success:
                local.verify_connect(
                    docker, IDS["CONNECT_IMAGE"], stage.java_safe, inspect
                )
            else:
                with self.assertRaisesRegex(
                    local.LocalImageError, "CONNECT_PROBE_FAILED"
                ):
                    local.verify_connect(
                        docker, IDS["CONNECT_IMAGE"], stage.java_safe, inspect
                    )
            create = docker.call_args_list[0].args[0]
            self.assertIn(IDS["CONNECT_IMAGE"], create)
            for arg in (
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--pull=never",
            ):
                self.assertIn(arg, create)
            self.assertNotIn("--env-file", create)
            self.assertNotIn("--volume", create)


class LocalCliTest(unittest.TestCase):
    """planから運用へ同じモード・不変IDが必要なことをCLI入口で確認する。"""

    def setUp(self):
        """私有領域にだけ合成receiptを書けるようにする。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.env = Path(temporary.name).resolve() / "site.env"
        self.receipt = self.env.with_name("local-poc-image-lock.json")
        self.env.with_name("tables.json").write_bytes(
            (
                '{"schema_version":1,"source":{"database":"'
                + values()["SQL_DATABASE"]
                + '"},"tables":[{"schema":"selection","table":"events",'
                '"enabled":true,"primary_key":["id"],"current_state":true,'
                '"capture_generation":"capture-' + "a" * 64 + '"}]}'
            ).encode()
        )
        self.namespace = self.env.with_name("namespace.json")
        self.namespace.write_bytes(
            (
                stage.ROOT
                / "infra/cdc-infrastructure/config/examples"
                / "cdc-namespace-example.json"
            ).read_bytes()
        )
        self.ids = dict(IDS)

    def run_cli(self, operation, *options, expected=0, head=HEAD):
        """Git/Docker/接続先を合成応答にし、CLIとreceiptは実コードを通す。"""
        args = [
            "cdc_infrastructure.py",
            "--env-file",
            str(self.env),
            "--table-config",
            str(self.env.with_name("tables.json")),
            "--namespace-config",
            str(self.namespace),
            *options,
            operation,
        ]
        error = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(sys, "argv", args),
            patch.object(stage, "read_settings", return_value=values()),
            patch.object(stage, "call", return_value=(0, head, "")),
            patch.object(
                stage.Runtime, "inspect_local_poc", return_value=dict(self.ids)
            ),
            patch.object(local, "verify_connect") as probe,
            patch.object(
                stage, "ensure_selected_topics", return_value=()
            ) as topics,
            redirect_stderr(error),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(stage.main(), expected)
        return error.getvalue(), probe.call_count, topics.call_count

    def test_receipt_mode_and_drift(self):
        """初回planだけが承認を記録し、後続のタグ変更は操作前に停止する。"""
        self.assertEqual(
            self.run_cli("plan", expected=1)[0], "IMAGE_NOT_IMMUTABLE\n"
        )
        error, probe, topics = self.run_cli(
            "topics", "--local-poc", "--initialize", expected=1
        )
        self.assertEqual(
            (error, probe, topics), ("LOCAL_POC_IMAGE_LOCK_REQUIRED\n", 0, 0)
        )
        self.assertEqual(self.run_cli("plan", "--local-poc"), ("", 1, 0))
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.receipt.read_text())["images"], IDS)
        self.assertEqual(
            self.run_cli("topics", "--local-poc", "--initialize"), ("", 0, 1)
        )
        self.ids["KAFKA_IMAGE"] = "sha256:" + "d" * 64
        self.assertEqual(
            self.run_cli("topics", "--local-poc", "--initialize", expected=1),
            ("LOCAL_POC_IMAGE_LOCK_MISMATCH\n", 0, 0),
        )
        self.assertEqual(
            self.run_cli("plan", "--local-poc", expected=1),
            ("LOCAL_POC_IMAGE_LOCK_MISMATCH\n", 0, 0),
        )

    def test_old_lock_blocks_new_approval(self):
        """旧記録を自動上書き・削除・再承認しない。"""
        legacy = self.env.with_name("site.env.local-poc.json")
        legacy.write_text("{}")
        legacy.chmod(0o600)
        self.assertEqual(
            self.run_cli("plan", "--local-poc", expected=1),
            ("LOCAL_POC_IMAGE_LOCK_MIGRATION_REQUIRED\n", 0, 0),
        )
        self.assertEqual(legacy.read_text(), "{}")
        self.assertFalse(self.receipt.exists())

    def test_image_lock_cannot_authorize_another_site_in_directory(self):
        """固定basenameでも、異なるenvを同じ承認として扱わない。"""
        self.assertEqual(self.run_cli("plan", "--local-poc"), ("", 1, 0))
        previous = self.receipt.read_bytes()
        self.env = self.env.with_name("another-site.env")
        self.assertEqual(
            self.run_cli("plan", "--local-poc", expected=1),
            ("LOCAL_POC_IMAGE_LOCK_MISMATCH\n", 0, 0),
        )
        self.assertEqual(self.receipt.read_bytes(), previous)

    def test_register_and_check_cannot_switch_modes(self):
        """後続入口でフラグを外したり、ローカルplanを飛ばしたりできない。"""
        for operation in ("register", "check"):
            with self.subTest(operation=operation):
                without_flag = self.run_cli(operation, expected=1)
                self.assertEqual(without_flag, ("IMAGE_NOT_IMMUTABLE\n", 0, 0))
                without_plan = self.run_cli(
                    operation, "--local-poc", expected=1
                )
                self.assertEqual(
                    without_plan, ("LOCAL_POC_IMAGE_LOCK_REQUIRED\n", 0, 0)
                )

    def test_existing_digest_and_oci_paths_take_precedence(self):
        """既存の承認方法はローカルフラグが付いても置き換えない。"""
        receipt_path = self.env.with_name("approved-oci.json")
        approved = {
            key: {"config": identity, "manifest": "sha256:" + "a" * 64}
            for key, identity in IDS.items()
        }
        refs = {
            key: f"example.invalid/{key.split('_')[0].lower()}@{identity}"
            for key, identity in IDS.items()
        }
        oci_refs = {
            key: stage.local_tag(key.split("_")[0].lower(), "oci", identity)
            for key, identity in IDS.items()
        }
        for refs_used, selected, options, expected, diagnostic in (
            (refs, None, [], 0, ""),
            (
                refs | {"CONNECT_IMAGE": values()["CONNECT_IMAGE"]},
                None,
                [],
                1,
                "IMAGE_NOT_IMMUTABLE\n",
            ),
            (oci_refs, approved, ["--oci-receipt", str(receipt_path)], 0, ""),
            (
                values(),
                None,
                ["--oci-receipt", str(receipt_path)],
                1,
                "APPROVED_OCI_RECEIPT_INVALID\n",
            ),
            (
                values(),
                approved,
                ["--oci-receipt", str(receipt_path)],
                1,
                "APPROVED_OCI_TAG_MISMATCH\n",
            ),
        ):
            arguments = [
                "cdc_infrastructure.py",
                "--env-file",
                str(self.env),
                "--table-config",
                str(self.env.with_name("tables.json")),
                "--local-poc",
                *options,
                "plan",
            ]
            err = io.StringIO()
            invalid = str(receipt_path) in options and selected is None
            with (
                self.subTest(
                    options=options, expected=expected, error=diagnostic
                ),
                patch.dict(os.environ, {}, clear=True),
                patch.object(sys, "argv", arguments),
                patch.object(
                    stage, "read_settings", return_value=values() | refs_used
                ),
                patch.object(
                    stage,
                    "archive_selection",
                    return_value=selected,
                    side_effect=stage.StageError(
                        "APPROVED_OCI_RECEIPT_INVALID"
                    )
                    if invalid
                    else None,
                ) as archive,
                patch.object(stage.Runtime, "approve_local_poc") as poc,
                redirect_stdout(io.StringIO()),
                redirect_stderr(err),
            ):
                self.assertEqual(stage.main(), expected)
            self.assertEqual(err.getvalue(), diagnostic)
            if options:
                archive.assert_called_once_with(receipt_path)
            else:
                archive.assert_not_called()
            poc.assert_not_called()

    def test_argparse_rejects_local_poc_abbreviation(self):
        """短い綴りで明示例外を起動できない。"""
        with (
            patch.object(
                sys,
                "argv",
                [
                    "cdc_infrastructure.py",
                    "--env-file",
                    str(self.env),
                    "--local-p",
                    "plan",
                ],
            ),
            patch.object(stage, "read_settings") as settings,
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as exit_code,
        ):
            stage.main()
        self.assertEqual(exit_code.exception.code, 2)
        settings.assert_not_called()

    @patch.dict(os.environ, {}, clear=True)
    def test_exec_never_reselects_local_compose_service(self):
        """未照合のコンテナには実行せず、照合後は常にフルIDで実行する。"""
        runtime = stage.Runtime(self.env, values(), local_poc=True)
        with patch.object(stage, "call") as docker:
            with self.assertRaisesRegex(stage.StageError, "NOT_VERIFIED"):
                runtime.execute(stage.CONNECT, ["id", "-u"])
            docker.assert_not_called()
            runtime.local_poc_containers[stage.CONNECT] = IDENT
            runtime.execute(stage.CONNECT, ["id", "-u"])
            runtime.execute(
                stage.CONNECT, ["curl", "--data-binary", "@-"], "fixture"
            )
            self.assertEqual(
                [item.args[0] for item in docker.call_args_list],
                [
                    [*runtime.docker, "exec", IDENT, "id", "-u"],
                    [
                        *runtime.docker,
                        "exec",
                        "-i",
                        IDENT,
                        "curl",
                        "--data-binary",
                        "@-",
                    ],
                ],
            )

    @patch.dict(os.environ, {}, clear=True)
    def test_existing_container_must_use_approved_id(self):
        """正しい環境名やタグだけでは稼働イメージの不一致を許可しない。"""
        runtime = stage.Runtime(self.env, values(), local_poc=True)
        runtime.local_poc_images = IDS
        key = "KAFKA_IMAGE"
        ident = IDS[key]
        for configured, observed, expected_error in (
            (ident, ident, None),
            (values()[key], ident, "CONTAINER_BOUNDARY_MISMATCH"),
            (ident, "sha256:" + "d" * 64, "RUNNING_LOCAL_POC_IMAGE_MISMATCH"),
        ):
            fields = (
                True,
                stage.PROJECT,
                stage.BROKER,
                configured,
                observed,
                None,
                None,
                {stage.RESOURCE_PREFIX + "_broker": {}},
                False,
                [],
            )
            inspected = (0, "\n".join(map(json.dumps, fields)), "")
            with (
                self.subTest(configured=configured, observed=observed),
                patch.object(stage, "check_mounts"),
                patch.object(
                    stage, "call", side_effect=[(0, IDENT, ""), inspected]
                ),
                patch.object(
                    runtime,
                    "execute",
                    side_effect=[(0, "1000", ""), (0, "", JAVA)],
                ),
            ):
                if expected_error:
                    with self.assertRaisesRegex(
                        stage.StageError, expected_error
                    ):
                        runtime.container(stage.BROKER, key, {"broker"})
                    runtime.execute.assert_not_called()
                else:
                    self.assertEqual(
                        runtime.container(stage.BROKER, key, {"broker"}), IDENT
                    )

    def test_git_drift_is_rejected_before_probe(self):
        """12桁接頭辞またはGit HEADの欠如は許可しない。"""
        error, probe, topics = self.run_cli(
            "plan", "--local-poc", expected=1, head="d" * 40
        )
        self.assertEqual(
            (error, probe, topics), ("LOCAL_POC_HEAD_MISMATCH\n", 0, 0)
        )
        self.assertFalse(self.receipt.exists())
