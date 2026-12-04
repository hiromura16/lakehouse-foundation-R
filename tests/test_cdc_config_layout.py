"""CDC の標準配置・優先順位の単体試験。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from cdc_config_layout import PathLayoutError, resolve_layout  # noqa: E402


class LayoutTest(unittest.TestCase):
    """外部設定から固定ホストパスに依存しない位置を解決する。"""

    def test_standard_layout(self):
        layout = resolve_layout(home="/synthetic", uid=123, environment={})
        self.assertEqual(
            layout.main_config,
            Path("/synthetic/.config/foundation-r/cdc/config.json"),
        )
        self.assertEqual(layout.tables.parent, layout.config / "tables")
        self.assertEqual(layout.secrets.parent, layout.config)
        self.assertEqual(layout.receipts.parent, layout.data)
        self.assertEqual(
            layout.runtime, Path("/run/user/123/foundation-r/cdc")
        )
        self.assertEqual(
            len(
                {
                    layout.config,
                    layout.data,
                    layout.state,
                    layout.cache,
                    layout.runtime,
                }
            ),
            5,
        )

    def test_cli_overrides_dedicated_env_then_xdg(self):
        env = {"XDG_CONFIG_HOME": "/xdg"}
        expected = (
            (None, env, "/xdg/foundation-r/cdc"),
            (None, {**env, "FOUNDATION_R_CDC_CONFIG_HOME": "/env"}, "/env"),
            ("/cli", {**env, "FOUNDATION_R_CDC_CONFIG_HOME": "/env"}, "/cli"),
        )
        for cli, environment, path in expected:
            with self.subTest(expected=path):
                layout = resolve_layout(
                    home="/synthetic",
                    uid=123,
                    environment=environment,
                    config_root=cli,
                )
                self.assertEqual(layout.config, Path(path))

    def test_invalid_explicit_path_is_not_silently_replaced(self):
        for path in ("relative", "/absolute/../escape"):
            with self.subTest(path=path), self.assertRaises(PathLayoutError):
                resolve_layout(
                    home="/synthetic",
                    uid=123,
                    environment={"FOUNDATION_R_CDC_CONFIG_HOME": path},
                )
