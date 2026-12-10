"""設定ルートの解決を既存環境への書き込みなしで照合する。"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cdc_infrastructure as cdc  # noqa: E402
from cdc_config_layout import resolve_layout  # noqa: E402
from cdc_operator_config import (  # noqa: E402
    OperatorConfigError,
    load_operator_config,
    parse_operator_config,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "infra/cdc-infrastructure/config/examples"


class OperatorConfigTest(unittest.TestCase):
    """合成データと一時パスだけを使う。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).absolute()
        self.layout = resolve_layout(
            home=self.root,
            uid=os.getuid(),
            environment={},
            config_root=self.root,
        )
        self.data = (EXAMPLES / "cdc-operator-example.json").read_bytes()
        self.layout.main_config.write_bytes(self.data)

    def test_read_and_reject_traversal(self):
        result = load_operator_config(self.layout)
        self.assertEqual(result.env_file, self.root / "compose.env")
        self.assertEqual(result.table_config, self.layout.tables)
        with self.assertRaisesRegex(
            OperatorConfigError, "^CDC_OPERATOR_CONFIG_PATH_INVALID$"
        ):
            parse_operator_config(
                self.layout, self.data.replace(b"compose.env", b"../hidden")
            )

    def test_group_writable_configuration_is_not_used(self):
        self.layout.main_config.chmod(0o660)
        with self.assertRaisesRegex(
            OperatorConfigError, "^CDC_OPERATOR_CONFIG_UNTRUSTED_FILE$"
        ):
            load_operator_config(self.layout)
        self.layout.main_config.chmod(0o600)
        self.root.chmod(0o770)
        with self.assertRaisesRegex(
            OperatorConfigError, "^CDC_OPERATOR_CONFIG_UNREADABLE$"
        ):
            load_operator_config(self.layout)

    def test_plan_namespace_only_with_absolute_explicit_override(self):
        tables = self.root / "explicit.json"
        example = EXAMPLES / "generic-cdc-tables-minimal.json"
        tables.write_bytes(example.read_bytes())
        (self.root / "profiles").mkdir(mode=0o700)
        (self.root / "profiles/namespace.json").write_bytes(
            (EXAMPLES / "cdc-namespace-example.json").read_bytes()
        )
        args = [
            "cdc_infrastructure.py",
            "--config-root",
            str(self.root),
            "--table-config",
            str(tables),
            "plan",
        ]
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(sys, "argv", args),
            patch.object(cdc, "Runtime"),
            patch.object(
                cdc,
                "read_settings",
                return_value={
                    "SQL_DATABASE": "dwh_poc",
                    "SQL_HOST": "fixture.sql.test",
                },
            ) as settings,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(cdc.main(), 0)
        output = json.loads(stdout.getvalue())
        self.assertIs(output["compose_start_performed"], False)
        self.assertEqual(output["table_config_path"], str(tables))
        self.assertEqual(set(output["enabled_tables"]), {"dbo.sample_records"})
        self.assertNotIn("stage3", output["topic_prefix"])
        settings.assert_called_once_with(
            self.root / "compose.env", private_root=self.root
        )

    def test_configuration_root_rejects_unimplemented_up(self):
        with (
            patch.object(
                sys,
                "argv",
                [
                    "cdc_infrastructure.py",
                    "--config-root",
                    str(self.root),
                    "--initialize",
                    "verify-local",
                ],
            ),
            patch.object(cdc, "Runtime") as runtime,
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(cdc.main(), 1)
        runtime.assert_not_called()
        self.assertIn(
            "CDC_CONFIG_ROOT_OPERATION_UNSUPPORTED", errors.getvalue()
        )
