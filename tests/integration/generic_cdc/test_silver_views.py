"""外部サービス不要でSilver SQLの境界と組立を検証する。"""

import unittest

from silver_views import (
    Source,
    current_sql,
    history_sql,
    verify_key_routing_sql,
)
from trino_readback import ReadbackError, Trino, checked_origin


class SilverSqlTest(unittest.TestCase):
    """ユーザー入力とCDCの意味をSQLに安全に反映する。"""

    def test_tombstone_and_delete_order(self) -> None:
        source = Source("local", "example", "dbo", "meter", ("id",), True)
        sql = current_sql(source, (("id", "BIGINT"),))
        self.assertIn("PARTITION BY primary_key_json", sql)
        self.assertIn("AND primary_key_json IN", sql)
        self.assertIn("SELECT primary_key_json FROM clean", sql)
        self.assertIn(")) = 1", sql)
        self.assertIn("operation IN ('r', 'c', 'u', 'd')", sql)
        self.assertNotIn("tombstone", sql)
        self.assertIn("WHERE source_rank = 1 AND operation <> 'd'", sql)
        self.assertIn("commit_lsn DESC NULLS LAST", sql)
        self.assertIn("change_lsn DESC NULLS LAST", sql)
        self.assertIn("event_serial_no DESC NULLS LAST", sql)
        self.assertLess(sql.index("row_number()"), sql.index("<> 'd'"))

    def test_quotes_and_unicode_preserved(self) -> None:
        source = Source("l'host", "raw", "経理", 'my" table', ("id",), True)
        sql = current_sql(source, (("my\"/'key", "VARCHAR"),))
        self.assertIn("source_logical_server = 'l''host'", sql)
        self.assertIn("source_schema = '経理'", sql)
        self.assertIn("source_table = 'my\" table'", sql)
        self.assertIn('AS "my""/\'key"', sql)

    def test_distinct_alias_for_similarly_named_tables(self) -> None:
        first = Source("host", "db", "a_b", "c", ("id",), True)
        second = Source("host", "db", "a", "b_c", ("id",), True)
        other_host = Source("new", "db", "a_b", "c", ("id",), True)
        self.assertNotEqual(first.view_prefix, second.view_prefix)
        self.assertNotEqual(first.view_prefix, other_host.view_prefix)
        self.assertRegex(first.view_prefix, r"^[a-z0-9_]+$")

    def test_primary_key_required_only_for_current_state(self) -> None:
        with self.assertRaises(ValueError):
            Source("host", "db", "s", "t", (), True)
        keyless = Source("host", "db", "s", "t", (), False)
        self.assertIn("CREATE VIEW", history_sql(keyless, ()))
        with self.assertRaises(ValueError):
            current_sql(keyless)

    def test_reject_unsupported_projection_or_shadowed_alias(self) -> None:
        source = Source("host", "db", "s", "t", ("id",), True)
        for fields in (
            (("x", "VARCHAR); DROP TABLE example"),),
            (("x", "DECIMAL(39,3)"),),
            (("x", "DECIMAL(12,13)"),),
            (("x", "VARCHAR"), ("X", "BIGINT")),
            (("event_id", "VARCHAR"),),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                current_sql(source, fields)

    def test_history_both_images_and_routing_guard(self) -> None:
        source = Source("host", "db", "s", "t", ("id", "line"), True)
        sql = history_sql(source, (("amount", "DECIMAL(12,3)"),))
        self.assertIn("json_parse(after_json)", sql)
        self.assertIn("json_parse(before_json)", sql)
        self.assertIn("AS before_row", sql)
        self.assertIn("AS after_row", sql)
        guard = verify_key_routing_sql(source)
        self.assertIn(
            "kafka_cluster_id, kafka_topic_id, kafka_partition", guard
        )

    def test_fixed_internal_origin_cannot_redirect_to_host_or_remote(self):
        self.assertEqual(
            checked_origin(
                "http://trino-generic-cdc:8080/v1/statement/",
                isolated_network=True,
            ),
            ("trino-generic-cdc", 8080),
        )
        for url in (
            "http://127.0.0.1:8080/",
            "https://trino-generic-cdc:8080/",
            "http://trino-generic-cdc:8081/",
            "http://trino-generic-cdc.external:8080/",
            "http://secret@trino-generic-cdc:8080/",
            "http://trino-generic-cdc:8080/?next=external",
        ):
            with self.subTest(url=url), self.assertRaises(ReadbackError):
                Trino(url, isolated_network=True)
        with self.assertRaises(ReadbackError):
            Trino("http://trino-generic-cdc:8080")

    def test_loopback_only_and_no_embedded_identity(self) -> None:
        self.assertEqual(
            checked_origin("http://127.0.0.1:18880"),
            (
                "127.0.0.1",
                18880,
            ),
        )
        for url in (
            "http://localhost:18880",
            "http://127.0.0.1:22",
            "http://127.0.0.1@service.invalid:18880",
            "http://name@127.0.0.1:18880",
            "https://127.0.0.1:18880",
            "http://127.0.0.1:18880/?next=/",
        ):
            with self.subTest(url=url), self.assertRaises(ReadbackError):
                Trino(url)


if __name__ == "__main__":
    unittest.main()
