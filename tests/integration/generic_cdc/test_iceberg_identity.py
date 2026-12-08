"""障害復旧の各段階でIcebergの親子関係を固定する。"""

import unittest

from iceberg_identity import compare

BEFORE = [["raw", 7, 6], ["bronze", 8, 4]]
RAW_APPENDED = [["raw", 1, 7], ["bronze", 8, 4]]
BOTH_APPENDED = [["raw", 1, 7], ["bronze", 2, 8]]


class IdentityTest(unittest.TestCase):
    """Catalogがない場合でも証跡の比較規則を確かめる。"""

    def test_expected_transitions(self):
        for fault, state in (
            ("raw", BEFORE),
            ("bronze", RAW_APPENDED),
            ("before", BOTH_APPENDED),
            ("after", BOTH_APPENDED),
            ("outage", BEFORE),
        ):
            with self.subTest(fault=fault):
                compare(BEFORE, state, fault)
                compare(state, BOTH_APPENDED, "recover-" + fault)

    def test_refuses_incomplete_stale_replaced_or_unrelated_snapshots(self):
        for after in (
            [["raw", 1, 7]],
            [["raw", 1, 7], ["bronze", 8, 4]],
            [["raw", 1, 7], ["other", 2, 8]],
            [["raw", 1, 7], ["bronze", 0, 8]],
            [["raw", 1, 7], ["bronze", 2, 4]],
        ):
            with self.subTest(after=after), self.assertRaises(ValueError):
                compare(BEFORE, after, "recover-outage")

    def test_refuses_extra_commit_during_idempotent_restore(self):
        extra = [["raw", 9, 1], ["bronze", 2, 8]]
        with self.assertRaises(ValueError):
            compare(BOTH_APPENDED, extra, "recover-after")
