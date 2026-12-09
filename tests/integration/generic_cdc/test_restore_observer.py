"""読み取り照合のfixtureは元のCDC位置と復元差分を明示的に証明する。"""

import unittest

from restore_observer import verify_positions


class RestoreObserverTest(unittest.TestCase):
    def setUp(self):
        self.topics = (
            "fixture.fresh.meters",
            "fixture.fresh.channels",
            "fixture.fresh.alerts",
            "fixture.fresh.segments",
            "fixture.stage_area.___",
        )
        self.original = {
            "checkpoints": [(topic, 0, 10, 2) for topic in self.topics]
        }
        self.kafka = [
            {"topic": topic, "partition": 0, "committed": 11}
            for topic in self.topics
        ]

    def test_both_exact_cases(self):
        verify_positions(self.original, self.original, self.kafka, "matches")
        stale = {
            "checkpoints": [
                (self.topics[0], 0, 9, 1),
                *self.original["checkpoints"][1:],
            ]
        }
        verify_positions(self.original, stale, self.kafka, "stale")

    def test_wrong_delta_or_missing_coordinate_is_not_accepted(self):
        for value in (8, 10, 11):
            stale = {
                "checkpoints": [
                    (self.topics[0], 0, value, 1),
                    *self.original["checkpoints"][1:],
                ]
            }
            with self.subTest(value=value), self.assertRaises(ValueError):
                verify_positions(self.original, stale, self.kafka, "stale")
        with self.assertRaises(ValueError):
            verify_positions(
                self.original, self.original, self.kafka[:-1], "matches"
            )
