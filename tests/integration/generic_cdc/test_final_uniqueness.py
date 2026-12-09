"""Trinoの全件一意性検証がRaw/Bronzeどちらでもfail-closedか確認。"""

import unittest

from trino_readback import ReadbackError, assert_unique_event_ids


class TrinoResult:
    """応答と実際に組み立てたSQLを既定順序で照合する。"""

    def __init__(self, raw, bronze):
        self.results = iter((raw, bronze))
        self.statements = []

    def query(self, statement):
        self.statements.append(statement)
        return next(self.results)


class FinalUniquenessTest(unittest.TestCase):
    def test_requires_nonempty_and_unique_in_each_layer(self):
        namespace = "generic_e2e_12345_2"
        trino = TrinoResult([[True]], [[True]])
        assert_unique_event_ids(trino, namespace)
        self.assertEqual(len(trino.statements), 2)
        for stmt in trino.statements:
            self.assertIn("count(*) > 0", stmt)
            self.assertIn("count(*) = count(DISTINCT event_id)", stmt)
        self.assertIn(
            namespace + "_raw_cdc.delivery_history", trino.statements[0]
        )
        self.assertIn(
            namespace + "_bronze_cdc.change_events", trino.statements[1]
        )

    def test_refuses_false_or_missing_result_in_each_layer(self):
        for raw, bronze in (
            ([[False]], [[True]]),
            ([[True]], [[False]]),
            ([], [[True]]),
            ([[True]], []),
        ):
            with (
                self.subTest(raw=raw, bronze=bronze),
                self.assertRaises(ReadbackError),
            ):
                assert_unique_event_ids(
                    TrinoResult(raw, bronze), "generic_e2e_12345_2"
                )
