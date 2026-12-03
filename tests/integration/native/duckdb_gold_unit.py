"""DuckDB定型集計の境界と結果を、同じ固定依存で確認する。"""

import unittest

import duckdb

if __spec__ is None:
    from duckdb_gold import PartialGold, connect, summarize
else:
    from native.gui.duckdb_gold import PartialGold, connect, summarize


class DuckdbGoldTest(unittest.TestCase):
    """公開世代に限定した日次生産クエリ。"""

    def setUp(self):
        """合成Goldだけを用意する。"""
        self.data = {
            "release_snapshot_id": "101",
            "table": "gold.factory_daily_production",
            "total_rows": 2,
            "rows": [
                {
                    "factory_id": "SYNTH",
                    "production_date": f"2026-01-0{i}",
                    "planned_qty": 20,
                    "good_qty": "8",
                    "reject_qty": 2,
                    "total_qty": 10,
                }
                for i in (1, 2)
            ],
        }

    def run_query(self, **kwargs):
        """既定引数を指定引数で上書きして照会する。"""
        return summarize(
            self.data,
            **(
                dict(
                    channel="files",
                    release="101",
                    query="production",
                    minimum_days=1,
                )
                | kwargs
            ),
        )

    def test_curated_aggregates(self):
        """集計値とパラメーターが適用される。"""
        (row,) = self.run_query()
        self.assertEqual(row["total_qty"], 20)
        self.assertEqual(row["yield_pct"], 80)
        (quality,) = self.run_query(query="quality")
        self.assertEqual(quality["reject_qty"], 4)
        self.assertEqual(quality["reject_pct"], 20)
        self.assertEqual(self.run_query(minimum_days=3), [])

    def test_rejects_unapproved_scope(self):
        """未知の操作・経路・世代や古い応答を受け付けない。"""
        for args in (
            {"query": "not-a-preset"},
            {"minimum_days": 2},
            {"channel": "sql"},
            {"release": "102"},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.run_query(**args)

    def test_rejects_incomplete_and_duplicate_data(self):
        """ページの一部分や重複した工場日を合計しない。"""
        self.data["total_rows"] = 3
        with self.assertRaises(PartialGold):
            self.run_query()
        self.data["total_rows"] = 2
        self.data["rows"][1] = self.data["rows"][0]
        with self.assertRaises(ValueError):
            self.run_query()

    def test_zero_volume_is_undefined(self):
        """分母0は0%と表示せず未定義にする。"""
        for row in self.data["rows"]:
            row.update(good_qty=0, reject_qty=0, total_qty=0)
        (result,) = self.run_query()
        self.assertIsNone(result["yield_pct"])

    def test_offline_thread_and_spill_limits(self):
        """DuckDB設定が外部アクセスと一時ファイルを有効にしない。"""
        with connect() as db:
            values = db.execute("""SELECT
                current_setting('enable_external_access'),
                current_setting('allow_unsigned_extensions'),
                current_setting('autoinstall_known_extensions'),
                current_setting('autoload_known_extensions'),
                current_setting('threads')
            """).fetchone()
            self.assertEqual(values, (False, False, False, False, 1))
            self.assertEqual(
                db.execute("SELECT version()").fetchone(),
                (f"v{duckdb.__version__}",),
            )


if __name__ == "__main__":
    unittest.main()
