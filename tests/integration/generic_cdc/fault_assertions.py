"""合成障害検証の実測値を3地点で比較する。障害注入は行わない。"""

from __future__ import annotations

from dataclasses import dataclass


class FaultAcceptanceError(RuntimeError):
    """業務ペイロードを表示せず、固定名の受入失敗を持つ。"""


@dataclass(frozen=True)
class Observed:
    """1つの配送座標に対する各サービスの読取結果。"""

    kafka_next: int
    postgres_last: int
    raw_copies: int
    bronze_copies: int
    quarantine_copies: int
    phase: str | None = None
    blocked_code: str | None = None

    def __post_init__(self) -> None:
        for count in (
            self.raw_copies,
            self.bronze_copies,
            self.quarantine_copies,
        ):
            if type(count) is not int or count < 0:
                raise FaultAcceptanceError("OBSERVATION_COUNT_INVALID")
        if (
            type(self.kafka_next) is not int
            or type(self.postgres_last) is not int
            or self.kafka_next < 0
            or self.postgres_last < -1
        ):
            raise FaultAcceptanceError("OBSERVATION_OFFSET_INVALID")


@dataclass(frozen=True)
class FaultTriplet:
    """障害注入前、停止後、正常復帰後の観測値。"""

    offset: int
    baseline: Observed
    failed: Observed
    recovered: Observed


def _check(condition: bool, label: str) -> None:
    if not condition:
        raise FaultAcceptanceError(label)


def assert_recovery(case: str, report: FaultTriplet) -> None:
    """手前の永続化段階と最終的な一意性を検査する。"""
    before, blocked, after = report.baseline, report.failed, report.recovered
    offset = report.offset
    _check(
        before.kafka_next == offset and before.postgres_last == offset - 1,
        "BASELINE_NOT_AT_EVENT",
    )
    _check(
        (before.raw_copies, before.bronze_copies, before.quarantine_copies)
        == (0, 0, 0),
        "NOT_A_FRESH_DELIVERY",
    )
    _check(blocked.kafka_next == before.kafka_next, "BROKER_MOVED_ON_FAILURE")
    _check(blocked.quarantine_copies == 0, "UNEXPECTED_QUARANTINE")
    if case in {"raw_commit", "raw_storage"}:
        _check(blocked.raw_copies == 0, "RAW_COMMITTED_TOO_SOON")
        _check(blocked.bronze_copies == 0, "BRONZE_COMMITTED_TOO_SOON")
    elif case in {"bronze_commit", "bronze_catalog"}:
        _check(blocked.raw_copies == 1, "RAW_NOT_DURABLE")
        _check(blocked.bronze_copies == 0, "BRONZE_COMMITTED_TOO_SOON")
    elif case in {"postgres_checkpoint", "kafka_commit"}:
        _check(
            (blocked.raw_copies, blocked.bronze_copies) == (1, 1),
            "ICEBERG_NOT_DURABLE",
        )
    else:
        raise FaultAcceptanceError("UNRECOGNIZED_FAULT_STAGE")
    expected = offset if case == "kafka_commit" else offset - 1
    _check(blocked.postgres_last == expected, "CONTROL_BOUNDARY_MISMATCH")
    _check(
        after.kafka_next == offset + 1 and after.postgres_last == offset,
        "RECOVERY_OFFSET_MISMATCH",
    )
    _check(
        (after.raw_copies, after.bronze_copies, after.quarantine_copies)
        == (1, 1, 0),
        "RECOVERY_EVENT_NOT_UNIQUE",
    )


def assert_poison(offset: int, actual: Observed) -> None:
    """不正原本はRawとQuarantineに残し、Bronzeには加えない。"""
    _check(
        (actual.raw_copies, actual.bronze_copies, actual.quarantine_copies)
        == (1, 0, 1),
        "POISON_RETENTION_MISMATCH",
    )
    _check(
        actual.kafka_next == offset + 1 and actual.postgres_last == offset,
        "POISON_ACK_WITHOUT_DURABILITY",
    )


def assert_gap_stopped(
    before: Observed, after: Observed, expected_code: str
) -> None:
    """証明できない復旧は、観測点と理由を変えずに停止する。"""
    _check(bool(expected_code), "EXPECTED_REASON_REQUIRED")
    _check(after.blocked_code == expected_code, "BLOCK_REASON_MISMATCH")
    _check(
        (after.kafka_next, after.postgres_last)
        == (before.kafka_next, before.postgres_last),
        "GAP_ADVANCED_POSITION",
    )
    _check(
        (after.raw_copies, after.bronze_copies, after.quarantine_copies)
        == (before.raw_copies, before.bronze_copies, before.quarantine_copies),
        "GAP_CHANGED_HISTORY",
    )
