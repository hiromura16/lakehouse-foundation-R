"""Kafka CLIの空グループ証明を、実行前に閉じた条件で検査する。"""

import unittest

from initial_status import empty_group_status


class EmptyGroupTest(unittest.TestCase):
    def test_exact_fixture_group_and_empty_members_required(self):
        group = "foundation-r-cdc-e2e-123-1-generic-consumer"
        header = "GROUP COORDINATOR (ID) ASSIGNMENT-STRATEGY STATE #MEMBERS"
        row = f"{group}   generic-broker:9092  (1)  -    Empty 0"
        report = f"\n{header}\n{row}\n"
        self.assertTrue(empty_group_status(report, group))
        for state in (
            report.replace("Empty 0", "Stable 1"),
            report.replace("Empty 0", "Empty 1"),
            report.replace("Empty 0", "Dead 0"),
            report.replace("broker:9092", "other:9092"),
            report + row,
            report.replace(group, group + "-other"),
            report + "\nError: refused\n",
        ):
            with self.subTest(state=state):
                self.assertFalse(empty_group_status(state, group))
        self.assertFalse(empty_group_status(report, "other"))
