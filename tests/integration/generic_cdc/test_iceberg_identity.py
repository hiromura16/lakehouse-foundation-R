"""障害復旧のメタデータ照合が別表や保存漏れを拒否する。"""

import unittest

from iceberg_identity import compare


class IdentityTest(unittest.TestCase):
    """Catalogがない場合でも証跡の比較規則を確かめる。"""

    def test_same_uuids_new_snapshots(self):
        compare([["raw", 7], ["bronze", 8]], [["raw", 1], ["bronze", 2]])

    def test_refuses_incomplete_stale_or_replaced_table(self):
        before = [["raw", 7], ["bronze", 8]]
        for after in (
            [["raw", 1]],
            [["raw", 1], ["bronze", 8]],
            [["raw", 1], ["other", 2]],
            [["raw", 1], ["bronze", 0]],
        ):
            with self.subTest(after=after), self.assertRaises(ValueError):
                compare(before, after)
