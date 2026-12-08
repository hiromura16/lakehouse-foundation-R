"""CDC トピック契約がデモ表数に依存しないことを確認する。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from cdc_topic_layout import (  # noqa: E402
    TopicLayoutError,
    TopicState,
    data_topic_name,
    topic_layout,
)


class TopicLayoutTest(unittest.TestCase):
    """新設・既存・無関係のトピックを読み取りだけで判定する。"""

    def layout(self, tables, infrastructure=("cfg", "off", "stat", "hist")):
        """隔離試験に任意名の基盤トピックを使用する。"""
        return topic_layout(
            infrastructure=infrastructure,
            prefix="proof-cdc",
            database="fixture",
            enabled_tables=tables,
        )

    def test_one_and_two_table_selection(self):
        a = "proof-cdc.fixture.dbo.alpha"
        b = "proof-cdc.fixture.log.beta"
        initial = self.layout(("dbo.alpha",))
        updated = self.layout(("log.beta", "dbo.alpha"))
        self.assertEqual(initial.infrastructure, updated.infrastructure)
        self.assertEqual(initial.data, (a,))
        self.assertEqual(updated.data, (a, b))
        self.assertEqual(
            updated.observe_data({a, "different-connector.topic"}),
            {a: TopicState.PRESENT_UNOBSERVED, b: TopicState.NOT_CREATED},
        )

    def test_pinned_debezium_utf16_name_contract(self):
        """BMP・補助平面・空白の変換と衝突をSQL名から独立して検査。"""
        self.assertEqual(
            data_topic_name("proof-cdc", "試験 DB", "受注.𠀀 明細"),
            "proof-cdc.___DB.__._____",
        )
        with self.assertRaisesRegex(
            TopicLayoutError, "CDC_TOPIC_NAME_COLLISION"
        ):
            self.layout(("dbo.表a", "dbo._a"))
        with self.assertRaisesRegex(
            TopicLayoutError, "CDC_TOPIC_NAME_INVALID"
        ):
            self.layout(("dbo." + "x" * 249,))

    def test_empty_and_colliding_names_fail_closed(self):
        for tables, infrastructure in (
            ((), ("cfg", "off", "stat", "hist")),
            (("dbo.alpha",), ("cfg", "cfg", "stat", "hist")),
            (
                ("dbo.alpha",),
                ("cfg", "off", "stat", "proof-cdc.fixture.dbo.alpha"),
            ),
            (
                ("dbo.alpha",),
                ("cfg", "off", "stat", "proof-cdc_fixture_dbo_alpha"),
            ),
        ):
            with (
                self.subTest(tables=tables),
                self.assertRaises(TopicLayoutError),
            ):
                self.layout(tables, infrastructure)
