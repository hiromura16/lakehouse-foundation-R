"""各障害検査が誤成功を受け入れないことを確認する。"""

import unittest
from dataclasses import replace

from fault_assertions import (
    FaultAcceptanceError,
    FaultTriplet,
    Observed,
    assert_gap_stopped,
    assert_poison,
    assert_recovery,
)


class FaultAssertionsTest(unittest.TestCase):
    """合成の実測値を照合する関数の失敗方向を検査する。"""

    def test_blocked_stage_and_final_idempotency(self) -> None:
        offset = 4
        before = Observed(offset, offset - 1, 0, 0, 0)
        after = Observed(offset + 1, offset, 1, 1, 0)
        expected = {
            "raw_commit": before,
            "raw_storage": before,
            "bronze_commit": replace(before, raw_copies=1),
            "bronze_catalog": replace(before, raw_copies=1),
            "postgres_checkpoint": replace(
                before, raw_copies=1, bronze_copies=1
            ),
            "kafka_commit": replace(after, kafka_next=offset),
        }
        for case, failed in expected.items():
            with self.subTest(case=case):
                report = FaultTriplet(offset, before, failed, after)
                assert_recovery(case, report)
                with self.assertRaisesRegex(
                    FaultAcceptanceError, "BROKER_MOVED_ON_FAILURE"
                ):
                    drift = replace(failed, kafka_next=offset + 1)
                    assert_recovery(case, replace(report, failed=drift))
                with self.assertRaisesRegex(
                    FaultAcceptanceError, "RECOVERY_EVENT_NOT_UNIQUE"
                ):
                    replay = replace(after, bronze_copies=2)
                    assert_recovery(case, replace(report, recovered=replay))

    def test_poison_requires_exactly_two_saves(self) -> None:
        good = Observed(5, 4, 1, 0, 1)
        assert_poison(4, good)
        with self.assertRaises(FaultAcceptanceError):
            assert_poison(4, replace(good, raw_copies=0))
        with self.assertRaises(FaultAcceptanceError):
            assert_poison(4, replace(good, quarantine_copies=0))

    def test_gap_neither_moves_state_nor_writes_history(self) -> None:
        before = Observed(5, 4, 0, 0, 0)
        stopped = replace(before, blocked_code="RETENTION_GAP")
        assert_gap_stopped(before, stopped, "RETENTION_GAP")
        with self.assertRaises(FaultAcceptanceError):
            assert_gap_stopped(before, stopped, "TOPIC_ID_CHANGED")
        with self.assertRaises(FaultAcceptanceError):
            assert_gap_stopped(
                before, replace(stopped, postgres_last=5), "RETENTION_GAP"
            )

    def test_invalid_observations_fail(self) -> None:
        with self.assertRaises(FaultAcceptanceError):
            Observed(1, 0, True, 0, 0)
        with self.assertRaises(FaultAcceptanceError):
            Observed(-1, 0, 0, 0, 0)


if __name__ == "__main__":
    unittest.main()
