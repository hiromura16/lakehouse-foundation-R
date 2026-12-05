"""CDC の外部テーブル設定を、合成データだけで検証する。"""

import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from scripts.cdc_table_config import (
    MAX_CONFIG_BYTES,
    MAX_TABLES,
    TableConfigError,
    load_table_config,
    parse_table_config,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "infra/cdc-infrastructure/config/examples"


def row(table: str, schema: str = "dbo", enabled: bool = True) -> dict:
    """合成設定のテーブル行を作る。"""
    return {"schema": schema, "table": table, "enabled": enabled}


def document(rows: list, **overrides: object) -> bytes:
    """合成設定を UTF-8 JSON の原本にする。"""
    value = {"version": 1, "database": "factory", "tables": rows}
    value.update(overrides)
    return json.dumps(value).encode("utf-8")


class TableConfigTests(unittest.TestCase):
    """件数、照合条件、診断とファイル境界を検証する。"""

    def assert_config_error(self, code, reader, *args):
        """失敗は入力内容ではなく一定のコードだけを返す。"""
        with self.assertRaises(TableConfigError) as error:
            reader(*args)
        self.assertEqual(error.exception.code, code)
        self.assertEqual(str(error.exception), code)

    def test_samples_cover_one_and_multiple_enabled_tables(self):
        """最小設定は1表、複数設定は無効行を除外する。"""
        one = load_table_config(EXAMPLES / "cdc-tables-minimal.json")
        self.assertEqual(one.enabled_tables, ("dbo.sample_records",))
        multiple = load_table_config(EXAMPLES / "cdc-tables-multiple.json")
        self.assertEqual(
            multiple.enabled_tables,
            ("dbo.equipment_events", "dbo.sample_records"),
        )
        self.assertIn("staging.sales_orders", multiple.configured_tables)
        self.assertNotIn("sales_orders", multiple.table_include_list)

    def test_regex_treats_name_as_literal_and_has_no_six_table_limit(self):
        """任意の表数を、意図しない正規表現の一致なしで渡す。"""
        for count in (1, 2, 9, 28):
            with self.subTest(count=count):
                rows = [row(f"events_{i}", "Capture") for i in range(count)]
                value = parse_table_config(document(rows))
                expressions = value.table_include_list.split(",")
                self.assertEqual(len(expressions), count)
                self.assertTrue(
                    any(
                        re.fullmatch(item, "Capture.events_0")
                        for item in expressions
                    )
                )
                self.assertFalse(
                    any(
                        re.fullmatch(item, "CaptureXevents_0")
                        for item in expressions
                    )
                )

    def test_order_does_not_change_connector_filter(self):
        """順序が変わってもフィルタは安定し、証跡は原本に紐付く。"""
        rows = [
            row("Zeta", "B"),
            row("beta", "a"),
            row("Hidden", enabled=False),
        ]
        first_bytes = document(rows)
        first = parse_table_config(first_bytes)
        second = parse_table_config(document(rows[::-1]))
        self.assertEqual(first.tables, second.tables)
        self.assertEqual(first.table_include_list, second.table_include_list)
        self.assertEqual(first.sha256, hashlib.sha256(first_bytes).hexdigest())
        self.assertNotEqual(first.sha256, second.sha256)

    def test_rejects_unsupported_version_and_unknown_keys(self):
        """未知版、浮動小数版、誤記したキーを暗黙に受け入れない。"""
        for version in (2, True, 1.0, "1", None):
            with self.subTest(version=version):
                self.assert_config_error(
                    "TABLE_CONFIG_UNSUPPORTED_VERSION",
                    parse_table_config,
                    document([row("events")], version=version),
                )
        self.assert_config_error(
            "TABLE_CONFIG_INVALID_KEYS",
            parse_table_config,
            document([row("events")], secret="must-not-escape"),
        )
        self.assert_config_error(
            "TABLE_CONFIG_INVALID_TABLE_KEYS",
            parse_table_config,
            document([dict(row("events"), typo="must-not-escape")]),
        )

    def test_bad_identifiers_and_non_boolean_flag(self):
        """SQL名として採用しない形式と bool 以外の有効フラグを拒否。"""
        for name in (
            "bad.dot",
            "bad,comma",
            "line\n",
            "1first",
            "a" * 129,
            "",
        ):
            with self.subTest(name=name):
                self.assert_config_error(
                    "TABLE_CONFIG_INVALID_SCHEMA",
                    parse_table_config,
                    document([row("events", schema=name)]),
                )
                self.assert_config_error(
                    "TABLE_CONFIG_INVALID_TABLE",
                    parse_table_config,
                    document([row(name)]),
                )
        self.assert_config_error(
            "TABLE_CONFIG_INVALID_DATABASE",
            parse_table_config,
            document([row("events")], database="other db"),
        )
        self.assert_config_error(
            "TABLE_CONFIG_INVALID_ENABLED",
            parse_table_config,
            document([dict(row("events"), enabled=1)]),
        )

    def test_duplicates_and_zero_enabled_are_rejected(self):
        """無効行も同一性の判定に含め、全表監視への退避を許さない。"""
        for repeated in (row("events"), row("Events", "DBO", False)):
            self.assert_config_error(
                "TABLE_CONFIG_DUPLICATE_TABLE",
                parse_table_config,
                document([row("events"), repeated]),
            )
        for rows in ([], [row("events", enabled=False)]):
            self.assert_config_error(
                "TABLE_CONFIG_NO_ENABLED_TABLES",
                parse_table_config,
                document(rows),
            )

    def test_invalid_json_duplicate_keys_and_limits(self):
        """パースの例外を丸め、入力サイズと表数に上限を置く。"""
        for data in (b"{must-not-escape", bytes([0xFF]), b"[" * 5000):
            self.assert_config_error(
                "TABLE_CONFIG_INVALID_JSON", parse_table_config, data
            )
        self.assert_config_error(
            "TABLE_CONFIG_DUPLICATE_KEY",
            parse_table_config,
            b'{"database":"a","database":"b"}',
        )
        self.assert_config_error(
            "TABLE_CONFIG_TOO_LARGE",
            parse_table_config,
            b" " * (MAX_CONFIG_BYTES + 1),
        )
        self.assert_config_error(
            "TABLE_CONFIG_INVALID_TABLES",
            parse_table_config,
            document([row(f"x{i}") for i in range(MAX_TABLES + 1)]),
        )

    def test_paths_links_and_non_regular_files(self):
        """絶対パスでもリンクや特殊ファイルを開いて解析しない。"""
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            target = folder / "tables.json"
            target.write_bytes(document([row("events")]))
            self.assertEqual(
                load_table_config(target).enabled_tables, ("dbo.events",)
            )
            file_link = folder / "link.json"
            file_link.symlink_to(target)
            dir_link = folder / "linked"
            dir_link.symlink_to(folder, target_is_directory=True)
            for path in (
                file_link,
                dir_link / target.name,
                folder / "missing",
            ):
                self.assert_config_error(
                    "TABLE_CONFIG_UNREADABLE", load_table_config, path
                )
            fifo = folder / "named-pipe"
            os.mkfifo(fifo)
            for path in (fifo, folder):
                self.assert_config_error(
                    "TABLE_CONFIG_NOT_REGULAR", load_table_config, path
                )
            for path in (Path("tables.json"), folder / "../tables.json"):
                self.assert_config_error(
                    "TABLE_CONFIG_PATH_INVALID", load_table_config, path
                )
            target.write_bytes(b" " * (MAX_CONFIG_BYTES + 1))
            self.assert_config_error(
                "TABLE_CONFIG_TOO_LARGE", load_table_config, target
            )
