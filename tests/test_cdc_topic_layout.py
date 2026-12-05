"""CDC トピック契約がデモ表数に依存しないことを確認する。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from cdc_topic_layout import (  # noqa: E402
    TopicLayoutError,
    TopicState,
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
