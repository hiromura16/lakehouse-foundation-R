"""新規名前空間の資源境界をDockerなしで検証する。"""

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cdc_infrastructure as cdc  # noqa: E402
from cdc_namespace_config import DEFAULT_NAMESPACE  # noqa: E402


class ManagedNamespaceGuardTest(unittest.TestCase):
    """照合前の実行や別プロジェクトの状態流用を拒否する。"""

    def setUp(self):
        self.runtime = object.__new__(cdc.Runtime)
        self.runtime.namespace = DEFAULT_NAMESPACE
        self.runtime.bootstrap = DEFAULT_NAMESPACE.bootstrap
        self.runtime.namespace_containers = {}
        self.runtime.managed_namespace = True
        self.runtime.local_poc = False
        self.runtime.docker = ["docker", "--context", "default"]
        self.runtime.environment = {}

    def test_explicit_tuning_of_existing_namespace_is_checked(self):
        """CPUだけの変更は既存証跡を維持し、実コンテナを照合する。"""
        configured = replace(
            cdc.LEGACY_NAMESPACE,
            sha256="a" * 64,
            broker_cpu_millis=1001,
        )
        self.assertEqual(
            configured.effective_sha256, cdc.LEGACY_NAMESPACE.effective_sha256
        )
        self.assertEqual(
            cdc.namespace_environment(configured)["CDC_INFRA_BROKER_CPUS"],
            "1.001",
        )
        with patch.object(cdc, "image_selection", return_value={}):
            runtime = cdc.Runtime(
                Path("synthetic.env"), {}, namespace=configured
            )
        self.assertTrue(runtime.managed_namespace)
        self.assertEqual(
            cdc.namespace_environment(
                replace(configured, broker_cpu_millis=1_234_567)
            )["CDC_INFRA_BROKER_CPUS"],
            "1234.567",
        )

    def test_cpu_effective_check_compares_at_millicpu_precision(self):
        """Composeの丸め差だけを許容し、実質的な設定差は拒否する。"""
        names = replace(DEFAULT_NAMESPACE, broker_cpu_millis=1001)
        self.runtime.namespace = names
        with patch.object(cdc, "call") as docker:
            for actual, accepted in (
                (1_000_999_999, True),
                (1_001_000_064, True),  # Compose v5.7.1で実測した値。
                (1_001_500_000, False),
                (1_002_000_000, False),
                ("invalid", False),
            ):
                with self.subTest(actual=actual):
                    docker.side_effect = [
                        (0, "Y|" * 6, ""),
                        (
                            0,
                            f"{actual}\n{names.broker_memory_mib * 1024**2}\n"
                            f"{names.log_size_mib}m\n{names.log_files}\n",
                            "",
                        ),
                    ]
                    if accepted:
                        self.runtime.verify_namespace_settings(
                            cdc.BROKER, "synthetic"
                        )
                    else:
                        with self.assertRaisesRegex(
                            cdc.StageError,
                            "^CDC_NAMESPACE_EFFECTIVE_LIMITS_MISMATCH$",
                        ):
                            self.runtime.verify_namespace_settings(
                                cdc.BROKER, "synthetic"
                            )

    def test_resource_ownership_requires_project_and_role(self):
        payload = json.dumps("wrong-project") + "\n" + json.dumps("broker_log")
        with (
            patch.object(cdc, "call", return_value=(0, payload, "")) as call,
            self.assertRaisesRegex(
                cdc.StageError, "^CDC_NAMESPACE_RESOURCE_OWNERSHIP_MISMATCH$"
            ),
        ):
            self.runtime.verify_namespace_resources(cdc.BROKER, {"broker"})
        self.assertEqual(call.call_count, 1)
        args = call.call_args.args[0]
        self.assertEqual(args[-1], "foundation-r-cdc_broker_log")
        self.assertNotIn(".Config.Env", args[-2])

    def test_exec_is_bound_to_verified_exact_container_id(self):
        with (
            patch.object(cdc, "call") as call,
            self.assertRaisesRegex(
                cdc.StageError, "^CDC_NAMESPACE_CONTAINER_NOT_VERIFIED$"
            ),
        ):
            self.runtime.execute(cdc.BROKER, ["true"])
        call.assert_not_called()

        ident = "a" * 64
        self.runtime.namespace_containers[cdc.BROKER] = ident
        with patch.object(cdc, "call") as call:
            self.runtime.execute(cdc.BROKER, ["true"])
        self.assertEqual(call.call_args.args[0][-3:], ["exec", ident, "true"])

    def test_verified_container_is_bound_before_uid_and_jvm_checks(self):
        ident = "a" * 64
        image = "example.invalid/kafka@sha256:" + "b" * 64
        self.runtime.compose = [
            "docker",
            "compose",
            "--project-name",
            "fixture",
        ]
        self.runtime.values = {"KAFKA_IMAGE": image}
        self.runtime.images = {"KAFKA_IMAGE": None}
        data = [
            True,
            DEFAULT_NAMESPACE.compose_project,
            cdc.BROKER,
            image,
            "sha256:" + "c" * 64,
            None,
            {},
            {"foundation-r-cdc_broker": {}},
            False,
            [],
        ]
        inspection = "\n".join(json.dumps(value) for value in data)
        with (
            patch.object(cdc, "check_mounts"),
            patch.object(
                self.runtime, "verify_namespace_settings"
            ) as settings,
            patch.object(
                self.runtime, "verify_namespace_resources"
            ) as resources,
            patch.object(
                cdc,
                "call",
                side_effect=[
                    (0, ident, ""),
                    (0, inspection, ""),
                    (0, json.dumps([image]), ""),
                    (0, "1001", ""),
                    (0, "", 'openjdk version "21.0.14" (build 21.0.14+12)'),
                ],
            ) as call,
        ):
            actual = self.runtime.container(
                cdc.BROKER, "KAFKA_IMAGE", {"broker"}
            )
        self.assertEqual(actual, ident)
        settings.assert_called_once_with(cdc.BROKER, ident)
        resources.assert_called_once_with(cdc.BROKER, {"broker"})
        self.assertEqual(
            self.runtime.namespace_containers, {cdc.BROKER: ident}
        )
        self.assertEqual(
            call.call_args_list[-2].args[0][-4:], ["exec", ident, "id", "-u"]
        )
        self.assertEqual(
            call.call_args_list[-1].args[0][-4:],
            ["exec", ident, "java", "-version"],
        )

    def test_oversized_receipt_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            with self.assertRaisesRegex(
                cdc.StageError, "^STATE_RECEIPT_TOO_LARGE$"
            ):
                cdc.output_state(path, {"synthetic": "x" * 80}, max_bytes=16)
            self.assertFalse(path.exists())
