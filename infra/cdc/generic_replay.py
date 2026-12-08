"""確定済み Raw から独立した監査用 Bronze を再構築する。"""

import hashlib
import re
from dataclasses import dataclass
from uuid import UUID

from infra.cdc.generic_contract import BoundaryError, canonical_json
from infra.cdc.generic_kafka import BrokerPartition
from infra.cdc.generic_runtime import _code, _event_rows, _range
from infra.cdc.generic_storage import IcebergHistory, Receipt


@dataclass(frozen=True)
class ReplayRequest:
    """オペレーターが指定した既存証跡と、一つの確定範囲。"""

    replay_id: str
    source_id: str
    cluster_id: str
    topic_id: str
    partition: int
    first_offset: int
    last_offset: int
    checkpoint_generation: int
    raw_table_uuid: str
    raw_snapshot_id: int
    destination_namespace: str

    def __post_init__(self):
        """履歴全体・稼働中グループへの曖昧な指定を受け付けない。"""
        if not all(
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
            for value in (self.replay_id, self.source_id)
        ) or not all(
            isinstance(value, str)
            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", value)
            for value in (self.cluster_id, self.topic_id)
        ):
            raise BoundaryError("INVALID_REPLAY_REQUEST")
        if (
            type(self.partition) is not int
            or not 0 <= self.partition < 1 << 31
            or type(self.first_offset) is not int
            or type(self.last_offset) is not int
            or not 0 <= self.first_offset <= self.last_offset < (1 << 63) - 1
            or self.last_offset - self.first_offset >= 1000
            or type(self.raw_snapshot_id) is not int
            or not 0 < self.raw_snapshot_id < 1 << 63
            or type(self.checkpoint_generation) is not int
            or not 0 < self.checkpoint_generation < 1 << 63
        ):
            raise BoundaryError("INVALID_REPLAY_REQUEST")
        try:
            if str(UUID(self.raw_table_uuid)) != self.raw_table_uuid:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise BoundaryError("INVALID_REPLAY_REQUEST") from None
        if self.destination_namespace != self.namespace_for(
            self.source_id,
            self.cluster_id,
            self.topic_id,
            self.partition,
            self.first_offset,
            self.last_offset,
            self.raw_table_uuid,
            self.raw_snapshot_id,
        ):
            raise BoundaryError("REPLAY_DESTINATION_SCOPE_MISMATCH")

    @staticmethod
    def namespace_for(
        source_id,
        cluster_id,
        topic_id,
        partition,
        first_offset,
        last_offset,
        raw_table_uuid,
        raw_snapshot_id,
    ):
        """元の表と範囲を変えた場合に同じ再構築先を使わない。"""
        scope = canonical_json(
            [
                source_id,
                cluster_id,
                topic_id,
                partition,
                first_offset,
                last_offset,
                raw_table_uuid,
                raw_snapshot_id,
            ]
        )
        label = hashlib.sha256(scope.encode("ascii")).hexdigest()[:30]
        return "replay_" + label


@dataclass(frozen=True)
class ReplayReceipt:
    """再構築結果を表す。稼働中のチェックポイントには適用しない。"""

    replay_id: str
    destination_namespace: str
    first_offset: int
    last_offset: int
    bronze_count: int
    quarantine_count: int
    bronze: Receipt
    quarantine: Receipt | None
    checkpoint_candidate_lsn: str | None
    includes_offset_zero: bool


def _record_matches(state, cp, source, request):
    """設定・DB・復元対象を一意に照合し、状態を推測しない。"""
    if state is None or cp is None or cp.raw is None:
        return False
    recorded = state.source
    return not (
        (recorded.source_id, recorded.topic, recorded.capture_generation)
        != (source.source_id, source.topic, source.capture_generation)
        or recorded.source_id != request.source_id
        or (cp.cluster_id, cp.topic_id)
        != (request.cluster_id, request.topic_id)
        or cp.generation != request.checkpoint_generation
        or cp.offset < request.last_offset
        or (cp.raw.table_uuid, cp.raw.snapshot_id)
        != (request.raw_table_uuid, request.raw_snapshot_id)
    )


def replay_history(*, source, request, control, catalog, live_namespace):
    """指定範囲だけを検証・再構築し、Kafka や現用 offset を変更しない。"""
    if (
        live_namespace.startswith("replay_")
        or live_namespace == request.destination_namespace
        or source.source_id != request.source_id
    ):
        raise BoundaryError("REPLAY_DESTINATION_SCOPE_MISMATCH")
    raw = IcebergHistory(catalog, live_namespace)
    target = IcebergHistory(catalog, request.destination_namespace)
    with control.writer_lock() as guard:
        cp = control.load_checkpoint(request.source_id, request.partition)
        state = control.load_source(request.source_id)
        if not _record_matches(state, cp, source, request):
            raise BoundaryError("REPLAY_SOURCE_SCOPE_MISMATCH")
        raw.verify("raw", cp.raw, guard)
        control.begin_replay(
            request.replay_id,
            request.source_id,
            request.partition,
            cp.generation,
            request.first_offset,
            request.last_offset,
        )
        try:
            deliveries = raw.replay_deliveries(
                request.topic_id,
                request.partition,
                request.first_offset,
                request.last_offset,
                guard,
                reference=cp.raw,
            )
            original = BrokerPartition(
                request.cluster_id,
                request.topic_id,
                source.topic,
                request.partition,
                request.first_offset,
                request.last_offset + 1,
                None,
            )
            first, last = _range(deliveries, original, request.first_offset)
            if last != request.last_offset:
                raise BoundaryError("RAW_REPLAY_NOT_PROVEN")
            raw.assert_present(
                "raw",
                [item.raw_row(source.source_id) for item in deliveries],
                guard,
                reference=cp.raw,
            )
            bronze, quarantine, lsn, _, _ = _event_rows(
                source, deliveries, None, None
            )
            bronze_proof = target.append("bronze", bronze, guard)
            quarantine_proof = (
                target.append("quarantine", quarantine, guard)
                if quarantine
                else None
            )
            # 先頭から連続する範囲以外はチェックポイント候補と呼ばない。
            report = ReplayReceipt(
                request.replay_id,
                request.destination_namespace,
                first,
                last,
                len(bronze),
                len(quarantine),
                bronze_proof,
                quarantine_proof,
                lsn if first == 0 else None,
                first == 0,
            )
        except Exception as exc:
            code = _code(exc)
            control.finish_replay(
                request.replay_id,
                request.source_id,
                request.partition,
                cp.generation,
                reason_code=code,
            )
            raise BoundaryError(code) from None
        control.finish_replay(
            request.replay_id,
            request.source_id,
            request.partition,
            cp.generation,
        )
        return report
