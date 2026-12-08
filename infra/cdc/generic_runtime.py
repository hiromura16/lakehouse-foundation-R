"""不変履歴、制御DB、Kafka の順に確定する汎用 CDC 実行処理。"""

import hashlib
import logging
import re
import secrets
from collections import defaultdict

from infra.cdc.generic_contract import (
    MAX_BATCH_BYTES,
    BoundaryError,
    Rejected,
    _read_json,
    bronze_row,
    canonical_json,
    delivery_size,
)
from infra.cdc.generic_kafka import KafkaDeliveries
from infra.cdc.generic_storage import (
    IcebergHistory,
    _verify_schema_window,
    validate_schema_progress,
)

_LOG = logging.getLogger(__name__)
_BATCH_LIMIT = 1000
_EMPTY = -1
_ACTIVE = ("polled", "raw_committed", "bronze_committed", "checkpointed")
_TRANSIENT = {
    "ICEBERG_COMMIT_NOT_CONFIRMED",
    "KAFKA_COMMIT_NOT_CONFIRMED",
    "KAFKA_METADATA_UNAVAILABLE",
    "KAFKA_ASSIGNMENT_LOST",
    "CDC_DEPENDENCY_UNAVAILABLE",
}


def _fields(contract):
    """制御DBには行スキーマ本体ではなく比較用のハッシュを渡す。"""
    fields = _read_json(contract.encode("ascii"))
    key = canonical_json(fields["key"])
    result = {
        "_key": {
            "type_fingerprint": hashlib.sha256(
                key.encode("ascii")
            ).hexdigest(),
            "nullable": False,
        }
    }
    for name, rules in fields["row"].items():
        value = canonical_json(rules)
        column = hashlib.sha256(name.encode("utf-8")).hexdigest()
        result[column] = {
            "type_fingerprint": hashlib.sha256(
                value.encode("ascii")
            ).hexdigest(),
            "nullable": rules.get("optional", False) is True,
        }
    return result


def _check_fields(previous, current):
    """互換済みの列を削除・変更した配送を自動受理しない。"""
    if previous is None:
        return
    if any(
        current.get(name) != meta for name, meta in previous.items()
    ) or any(
        not meta["nullable"]
        for name, meta in current.items()
        if name not in previous
    ):
        raise BoundaryError("SCHEMA_CHANGE_REQUIRES_APPROVAL")


def _code(exc):
    """診断・ログへ固定コードのみ通す。"""
    if isinstance(exc, BoundaryError):
        value = str(exc)
        if re.fullmatch(r"[A-Z0-9_]{1,64}", value):
            return value
    # 制御ストアが固定文字列を返す場合も、例外の内容は公開しない。
    return "CDC_DEPENDENCY_UNAVAILABLE"


def _phase(name):
    """ストアは列挙値だけを受け付ける。"""
    from infra.cdc_control.model import BatchPhase

    return BatchPhase(name)


def _proof(receipt):
    """ストアの境界型に変換する。"""
    from infra.cdc_control.model import TableProof

    return TableProof(receipt.table_uuid, receipt.snapshot_id)


def _checkpoint_proof(lsn, raw, bronze):
    """最終証跡の型を制御DBとそろえる。"""
    from infra.cdc_control.model import CheckpointProof

    return CheckpointProof(lsn, raw, bronze)


def _source(s, broker):
    """設定と実 Topic の対応を制御ストアの型に変換する。"""
    from infra.cdc_control.model import Source

    return Source(
        s.source_id,
        s.logical_server,
        s.database,
        s.schema,
        s.table,
        s.topic,
        broker.cluster_id,
        broker.topic_id,
        s.primary_key,
        s.current_state,
        s.capture_generation,
    )


class _HardDeliveryError(BoundaryError):
    """確定できない原本の隔離と、理由コードだけを運ぶ。"""

    def __init__(self, code, delivery):
        super().__init__(code)
        self.delivery = delivery


def _event_rows(source, deliveries, fields, lsn, *, check_schema=None):
    """正しい履歴と隔離原本を分け、受理できる列の進化を検査する。"""
    bronze, quarantine = [], []
    fingerprint = None
    for delivery in deliveries:
        try:
            try:
                row, contract = bronze_row(source, delivery)
            except Rejected as exc:
                quarantine.append(
                    delivery.quarantine_row(source.source_id, str(exc))
                )
                continue
            row_lsn = row["commit_lsn"]
            if row_lsn is not None:
                if lsn is not None and row_lsn < lsn:
                    raise BoundaryError("CDC_LSN_REGRESSION")
                lsn = row_lsn
            if contract is not None:
                observed = _fields(contract)
                _check_fields(fields, observed)
                if check_schema is not None:
                    check_schema(
                        delivery, observed, row["schema_version"], row_lsn
                    )
                fingerprint = row["schema_version"]
                fields = observed
            bronze.append(row)
        except BoundaryError as exc:
            raise _HardDeliveryError(_code(exc), delivery) from None
    return bronze, quarantine, lsn, fingerprint, fields


def _range(deliveries, broker, first):
    """一つの partition の連続した配送だけを確定対象にする。"""
    if not deliveries or len(deliveries) > _BATCH_LIMIT:
        raise BoundaryError("INVALID_BATCH_SIZE")
    if sum(map(delivery_size, deliveries)) > MAX_BATCH_BYTES:
        raise BoundaryError("CDC_IN_FLIGHT_LIMIT")
    for offset, delivery in enumerate(deliveries, start=first):
        p = delivery.position
        if (p.cluster_id, p.topic_id, p.topic, p.partition, p.offset) != (
            broker.cluster_id,
            broker.topic_id,
            broker.topic,
            broker.partition,
            offset,
        ):
            raise BoundaryError("KAFKA_DELIVERY_GAP_OR_TOPIC_DIFFERS")
    return first, deliveries[-1].position.offset


class Ingestor:
    """保存・チェックポイント・配送確認の境界を共通化する。"""

    def __init__(self, sources, control, storage, broker):
        """明示された対象表だけを受け付ける。"""
        self.sources = {source.topic: source for source in sources}
        if not self.sources or len(self.sources) != len(sources):
            raise BoundaryError("INVALID_SOURCE_ALLOWLIST")
        self.control = control
        self.storage = storage
        self.broker = broker
        self.owned = {}
        self.recovery = {}
        self.raw_recovery = {}

    def _block(self, source, broker, generation, exc):
        """元の値を記録せず、修復が必要な状態を制御DBへ記録する。"""
        code = _code(exc)
        if code not in _TRANSIENT:
            try:
                self.control.block_source(
                    source.source_id, broker.partition, generation, code
                )
            except Exception:
                _LOG.warning("CDC_BLOCK_RECORD_NOT_CONFIRMED")
        return code

    @staticmethod
    def _saved_check(checkpoint, broker):
        """論理名の一致だけで別のブローカー・Topic を使わない。"""
        if (
            checkpoint.cluster_id != broker.cluster_id
            or checkpoint.topic_id != broker.topic_id
        ):
            raise BoundaryError("KAFKA_TOPIC_ID_CHANGED")

    def _iceberg(self, cp, guard):
        """処理済み位置に保存された Iceberg 証跡を照合する。"""
        if cp.offset >= 0:
            if (
                cp.raw is None
                or cp.raw.snapshot_id is None
                or cp.bronze is None
            ):
                raise BoundaryError("CHECKPOINT_RECEIPTS_UNVERIFIED")
            self.storage.verify("raw", cp.raw, guard)
            self.storage.verify("bronze", cp.bronze, guard)

    def _verify_checkpoint_content(self, source, broker, cp, guard):
        """起動時は確定末尾の原本・分類と、BronzeのLSNを照合する。"""
        if cp.offset < 0:
            return
        last = self.storage.replay_deliveries(
            broker.topic_id,
            broker.partition,
            cp.offset,
            cp.offset,
            guard,
            reference=cp.raw,
        )
        _range(last, broker, cp.offset)
        self.storage.assert_present(
            "raw",
            [x.raw_row(source.source_id) for x in last],
            guard,
            reference=cp.raw,
        )
        bronze, quarantine, _, _, _ = _event_rows(source, last, None, None)
        self.storage.assert_present("bronze", bronze, guard)
        if quarantine:
            self.storage.assert_present("quarantine", quarantine, guard)
        self.storage.verify_lsn(broker, cp.offset, cp.last_lsn, guard)

    def _begin_replay(self, source, broker, generation, pending):
        """承認済み未確定範囲の再生を開始し、受領照合に使う識別子を返す。"""
        identity = (
            secrets.token_hex(32),
            source.source_id,
            broker.partition,
            generation,
        )
        self.control.begin_replay(
            *identity,
            pending.first_offset,
            pending.last_offset,
            pending_batch_id=pending.batch_id,
        )
        return identity

    def _finish_replay(self, identity):
        """状態確定と再生記録の間の障害を成功と推定しない。"""
        try:
            self.control.finish_replay(*identity)
        except Exception:
            raise BoundaryError("CDC_REPLAY_TERMINAL_UNVERIFIED") from None

    def _replay_failed(self, identity, exc):
        """従属の記録エラーで元の失敗理由を隠さない。"""
        try:
            self.control.finish_replay(*identity, reason_code=_code(exc))
        except Exception:
            _LOG.warning("CDC_REPLAY_FAILURE_RECORD_NOT_CONFIRMED")

    def _recover_checkpointed(self, source, broker, cp, pending, guard):
        """コミット応答がない最終 batch だけを原本と照合し回復する。"""
        if pending.last_offset != cp.offset:
            raise BoundaryError("BATCH_CHECKPOINT_MISMATCH")
        if pending.raw != cp.raw or pending.bronze != cp.bronze:
            raise BoundaryError("BATCH_CHECKPOINT_MISMATCH")
        if broker.committed == cp.offset + 1:
            self.control.advance_batch(
                pending.batch_id,
                cp.generation,
                _phase("checkpointed"),
                _phase("kafka_committed"),
            )
            return
        if _committed(broker) != pending.first_offset:
            raise BoundaryError("KAFKA_CHECKPOINT_DIVERGED")
        identity = self._begin_replay(source, broker, cp.generation, pending)
        try:
            deliveries = self.storage.replay_deliveries(
                broker.topic_id,
                broker.partition,
                pending.first_offset,
                pending.last_offset,
                guard,
                reference=cp.raw,
            )
            _range(deliveries, broker, pending.first_offset)
            bronze, quarantine, lsn, _, _ = _event_rows(
                source, deliveries, None, None
            )
            if lsn is not None and lsn != cp.last_lsn:
                raise BoundaryError("RECOVERY_LSN_MISMATCH")
            self.storage.assert_present(
                "raw",
                [x.raw_row(source.source_id) for x in deliveries],
                guard,
                reference=cp.raw,
            )
            self.storage.assert_present("bronze", bronze, guard)
            if quarantine:
                self.storage.assert_present("quarantine", quarantine, guard)
        except Exception as exc:
            self._replay_failed(identity, exc)
            raise
        self.recovery[(broker.topic, broker.partition)] = (
            pending.batch_id,
            identity,
        )

    def assign(self, broker):
        """再起動・再割当て時に整合を確認した開始位置を返す。"""
        source = self.sources.get(broker.topic)
        if source is None:
            raise BoundaryError("UNSELECTED_TOPIC")
        key = (broker.topic, broker.partition)
        self.recovery.pop(key, None)
        self.raw_recovery.pop(key, None)
        with self.control.writer_lock() as guard:
            guard.assert_held()
            recorded = self.control.load_source(source.source_id)
            if recorded is not None:
                old = recorded.source
                if (old.cluster_id, old.topic_id) != (
                    broker.cluster_id,
                    broker.topic_id,
                ):
                    self.control.record_identity_conflict(
                        source.source_id,
                        broker.partition,
                        old.cluster_id,
                        old.topic_id,
                        broker.cluster_id,
                        broker.topic_id,
                    )
                    raise BoundaryError("KAFKA_TOPIC_ID_CHANGED")
            if recorded is not None and (
                recorded.source.capture_generation != source.capture_generation
            ):
                self.control.record_capture_conflict(
                    source.source_id,
                    broker.partition,
                    recorded.source.capture_generation,
                    source.capture_generation,
                )
                raise BoundaryError("CAPTURE_GENERATION_CHANGED")
            self.control.register_source(_source(source, broker))
            cp = self.control.claim_generation(
                source.source_id,
                broker.partition,
                broker.cluster_id,
                broker.topic_id,
                _EMPTY,
            )
            try:
                self._saved_check(cp, broker)
                self._iceberg(cp, guard)
                self._verify_checkpoint_content(source, broker, cp, guard)
                expected = cp.offset + 1
                if not broker.low <= expected <= broker.high:
                    raise BoundaryError("KAFKA_RETENTION_GAP_OR_RESET")
                pending = self.control.load_pending(
                    source.source_id, broker.partition
                )
                if pending is not None and pending.phase not in _ACTIVE:
                    raise BoundaryError("BATCH_REVIEW_REQUIRED")
                if pending is not None and pending.phase == "checkpointed":
                    self._recover_checkpointed(
                        source, broker, cp, pending, guard
                    )
                elif _committed(broker) != expected:
                    raise BoundaryError("KAFKA_CHECKPOINT_DIVERGED")
                elif pending is not None and pending.first_offset != expected:
                    raise BoundaryError("BATCH_CHECKPOINT_MISMATCH")
                if pending is not None and pending.phase in (
                    "raw_committed",
                    "bronze_committed",
                ):
                    if (
                        pending.raw is None
                        or pending.last_offset >= broker.high
                    ):
                        raise BoundaryError("BATCH_RAW_RECEIPT_UNVERIFIED")
                    self.storage.verify("raw", pending.raw, guard)
                    # 保持するのは範囲情報のみ。割当て後に1区画ずつ読む。
                    self.raw_recovery[key] = (
                        pending.first_offset,
                        pending.last_offset,
                    )
                    expected = pending.last_offset + 1
            except Exception as exc:
                code = self._block(source, broker, cp.generation, exc)
                raise BoundaryError(code) from None
            self.owned[key] = (source, broker, cp.generation)
            return expected

    def after_assign(self):
        """Kafkaが割当てを受理してから、照合済みの確認を再送する。"""
        for key, (batch_id, identity) in list(self.recovery.items()):
            source, broker, generation = self.owned[key]
            with self.control.writer_lock() as guard:
                try:
                    cp = self.control.load_checkpoint(
                        source.source_id, broker.partition
                    )
                    if cp is None or cp.generation != generation:
                        raise BoundaryError("STALE_CHECKPOINT_GENERATION")
                    self._iceberg(cp, guard)
                    guard.assert_held()
                    self.broker.commit(
                        broker, cp.offset + 1, prior=broker.committed
                    )
                    self.control.advance_batch(
                        batch_id,
                        generation,
                        _phase("checkpointed"),
                        _phase("kafka_committed"),
                    )
                except Exception as exc:
                    self._replay_failed(identity, exc)
                    raise
                self._finish_replay(identity)
                del self.recovery[key]

        for key, (first, last) in list(self.raw_recovery.items()):
            source, broker, generation = self.owned[key]
            identity = None
            try:
                with self.control.writer_lock() as guard:
                    pending = self.control.load_pending(
                        source.source_id, broker.partition
                    )
                    if pending is None or (
                        pending.generation,
                        pending.first_offset,
                        pending.last_offset,
                    ) != (generation, first, last):
                        raise BoundaryError("BATCH_REPLAY_RANGE_MISMATCH")
                    identity = self._begin_replay(
                        source, broker, generation, pending
                    )
                    deliveries = self.storage.replay_deliveries(
                        broker.topic_id,
                        broker.partition,
                        first,
                        last,
                        guard,
                        reference=pending.raw,
                    )
                    _range(deliveries, broker, first)
                    self.storage.assert_present(
                        "raw",
                        [
                            item.raw_row(source.source_id)
                            for item in deliveries
                        ],
                        guard,
                        reference=pending.raw,
                    )
                self.ingest(key, deliveries)
            except Exception as exc:
                if identity is not None:
                    self._replay_failed(identity, exc)
                raise
            self._finish_replay(identity)
            del self.raw_recovery[key]

    def _checkpoint(
        self, source, broker, batch, generation, deliveries, guard
    ):
        """保存済み段階を後退させず、実際の保存証跡で検査する。"""
        cp = self.control.load_checkpoint(source.source_id, broker.partition)
        if cp is None or cp.generation != generation:
            raise BoundaryError("STALE_CHECKPOINT_GENERATION")
        state = self.control.load_source(source.source_id)
        if state is None or state.status != "active":
            raise BoundaryError("SOURCE_NOT_ACTIVE")
        original_phase = batch.phase
        raw = [event.raw_row(source.source_id) for event in deliveries]
        if batch.phase == "polled":
            raw_proof = _proof(self.storage.append("raw", raw, guard))
            self.control.advance_batch(
                batch.batch_id,
                generation,
                _phase("polled"),
                _phase("raw_committed"),
                proof=raw_proof,
            )
        else:
            raw_proof = batch.raw
        if raw_proof is None:
            raise BoundaryError("BATCH_RAW_RECEIPT_UNVERIFIED")
        self.storage.verify("raw", raw_proof, guard)
        self.storage.assert_present("raw", raw, guard, reference=raw_proof)
        # 再配送の受信時刻ではなく、原本に確定した時刻を派生行に使う。
        deliveries = self.storage.replay_deliveries(
            broker.topic_id,
            broker.partition,
            batch.first_offset,
            batch.last_offset,
            guard,
            reference=raw_proof,
        )
        if (
            _range(deliveries, broker, batch.first_offset)[1]
            != batch.last_offset
        ):
            raise BoundaryError("BATCH_REPLAY_RANGE_MISMATCH")

        global_fields = state.schema_contract
        global_fingerprint = state.schema_fingerprint
        versions = []

        def collect_schema(delivery, observed, fingerprint, event_lsn):
            """Raw と同じ原本から得た順番の維持に使う。"""
            versions.append((delivery, observed, fingerprint, event_lsn))

        try:
            bronze, quarantine, lsn, fingerprint, fields = _event_rows(
                source,
                deliveries,
                cp.schema_contract,
                cp.last_lsn,
                check_schema=collect_schema,
            )
        except _HardDeliveryError as exc:
            self.storage.append(
                "quarantine",
                [exc.delivery.quarantine_row(source.source_id, _code(exc))],
                guard,
            )
            raise

        if versions:
            candidates = (
                bronze
                if original_phase in ("raw_committed", "bronze_committed")
                else ()
            )
            windows = self.storage.schema_windows(
                source.source_id,
                guard,
                baseline=cp.bronze,
                receipt=batch.bronze
                if original_phase == "bronze_committed"
                else None,
                resumed_rows=candidates,
            )
            try:
                for delivery, observed, version, event_lsn in versions:
                    if global_fields != observed:
                        try:
                            _check_fields(global_fields, observed)
                        except BoundaryError:
                            _check_fields(observed, global_fields)
                            if event_lsn is None:
                                raise BoundaryError(
                                    "CDC_SCHEMA_ORDER_UNVERIFIED"
                                )
                            _verify_schema_window(
                                windows, version, global_fingerprint, event_lsn
                            )
                            continue
                    validate_schema_progress(
                        windows, global_fingerprint, version, event_lsn
                    )
                    global_fields, global_fingerprint = observed, version
            except BoundaryError as exc:
                self.storage.append(
                    "quarantine",
                    [
                        *quarantine,
                        delivery.quarantine_row(source.source_id, _code(exc)),
                    ],
                    guard,
                )
                raise

        kwargs = {}
        if fingerprint is not None and fingerprint != cp.schema_fingerprint:
            kwargs["partition_schema_update"] = (
                cp.schema_fingerprint,
                fingerprint,
                fields,
            )
        if global_fingerprint != state.schema_fingerprint:
            kwargs["schema_update"] = (
                state.schema_fingerprint,
                global_fingerprint,
                global_fields,
            )

        if batch.phase in ("polled", "raw_committed"):
            bronze_proof = _proof(self.storage.append("bronze", bronze, guard))
            if quarantine:
                self.storage.append("quarantine", quarantine, guard)
            self.control.advance_batch(
                batch.batch_id,
                generation,
                _phase("raw_committed"),
                _phase("bronze_committed"),
                proof=bronze_proof,
            )
        else:
            bronze_proof = batch.bronze
            if bronze_proof is None:
                raise BoundaryError("BATCH_BRONZE_RECEIPT_UNVERIFIED")
            self.storage.verify("bronze", bronze_proof, guard)
            self.storage.assert_present("bronze", bronze, guard)
            if quarantine:
                self.storage.assert_present("quarantine", quarantine, guard)
        proof = _checkpoint_proof(lsn, raw_proof, bronze_proof)
        self.control.checkpoint_batch(
            batch.batch_id, generation, proof, **kwargs
        )

    def ingest(self, key, deliveries):
        """単一 partition の1バッチを決まった順序で確定する。"""
        if key not in self.owned:
            raise BoundaryError("KAFKA_ASSIGNMENT_LOST")
        source, broker, generation = self.owned[key]
        with self.control.writer_lock() as guard:
            cp = self.control.load_checkpoint(
                source.source_id, broker.partition
            )
            if cp is None or cp.generation != generation:
                raise BoundaryError("STALE_CHECKPOINT_GENERATION")
            batch = None
            stage = "polled"
            committed = False
            try:
                current = self.broker.assert_same_partition(broker)
                if not current.low <= cp.offset + 1 <= current.high:
                    raise BoundaryError("KAFKA_RETENTION_GAP_OR_RESET")
                if _committed(current) != cp.offset + 1:
                    raise BoundaryError("KAFKA_CHECKPOINT_DIVERGED")
                self._iceberg(cp, guard)
                first, last = _range(deliveries, broker, cp.offset + 1)
                pending = self.control.load_pending(
                    source.source_id, broker.partition
                )
                if pending is not None and (
                    (pending.first_offset, pending.last_offset)
                    != (first, last)
                    or pending.phase not in _ACTIVE[:3]
                ):
                    raise BoundaryError("BATCH_REPLAY_RANGE_MISMATCH")
                batch = pending or self.control.begin_batch(
                    source.source_id, broker.partition, generation, first, last
                )
                stage = batch.phase
                self._checkpoint(
                    source, broker, batch, generation, deliveries, guard
                )
                stage = "checkpointed"
                guard.assert_held()
                self.broker.commit(broker, last + 1, prior=current.committed)
                committed = True
                self.control.advance_batch(
                    batch.batch_id,
                    generation,
                    _phase("checkpointed"),
                    _phase("kafka_committed"),
                )
                _LOG.info(
                    "CDC_BATCH_COMMITTED events=%s partition=%s",
                    len(deliveries),
                    broker.partition,
                )
            except Exception as exc:
                code = _code(exc)
                persist_blocked = False
                if batch is not None:
                    # 保存処理が途中まで成功した場合は、実段階を読み直す。
                    # Kafka 側だけ成功した可能性がある場合も状態を偽らない。
                    try:
                        active = self.control.load_pending(
                            source.source_id, broker.partition
                        )
                        if active is not None:
                            retryable = code in _TRANSIENT or committed
                            self.control.record_failure(
                                batch.batch_id,
                                generation,
                                _phase(active.phase),
                                code,
                                retryable,
                            )
                            # 非再試行の記録で source も停止する。
                            persist_blocked = not retryable
                    except Exception:
                        pass
                if not persist_blocked:
                    self._block(source, broker, generation, exc)
                _LOG.warning("CDC_BATCH_STOP code=%s stage=%s", code, stage)
                raise BoundaryError(code) from None

    def pending_length(self, key):
        """再起動前の未確定バッチと同じ範囲を再配送から得る。"""
        source, broker, _ = self.owned[key]
        pending = self.control.load_pending(source.source_id, broker.partition)
        if pending is None:
            return None
        if pending.phase not in _ACTIVE[:3]:
            raise BoundaryError("BATCH_REVIEW_REQUIRED")
        length = pending.last_offset - pending.first_offset + 1
        if not 0 < length <= _BATCH_LIMIT:
            raise BoundaryError("INVALID_BATCH_SIZE")
        return length


def _committed(broker):
    """新規グループにだけ、オフセット0を未確定の起点とする。"""
    return 0 if broker.committed is None else broker.committed


def run(
    *,
    sources,
    kafka_settings,
    group_id,
    poll_seconds,
    batch_size,
    catalog,
    control,
    namespace,
):
    """選択済みの Kafka partition を停止指示まで順番に処理する。"""
    if type(batch_size) is not int or not 0 < batch_size <= _BATCH_LIMIT:
        raise BoundaryError("INVALID_BATCH_SIZE")
    if type(poll_seconds) not in (int, float) or not 0 < poll_seconds <= 60:
        raise BoundaryError("INVALID_POLL_TIMEOUT")
    if not isinstance(namespace, str) or namespace.startswith("replay_"):
        raise BoundaryError("INVALID_ICEBERG_NAMESPACE")
    broker = KafkaDeliveries(kafka_settings, group_id)
    ingestor = Ingestor(
        sources, control, IcebergHistory(catalog, namespace), broker
    )
    queue = defaultdict(list)
    pending = {}
    bytes_used = 0

    def remove(key):
        """確定・再割当てされたバッファの容量を回収する。"""
        nonlocal bytes_used
        items = queue.pop(key, [])
        bytes_used -= sum(map(delivery_size, items))
        pending.pop(key, None)
        return items

    def flush(key):
        """正常な確定処理を通し、容量確保を理由に配送を捨てない。"""
        ingestor.ingest(key, remove(key))

    def assigned(partition):
        """以前のグループ割当てから取った未確定バッファを破棄する。"""
        key = (partition.topic, partition.partition)
        remove(key)
        offset = ingestor.assign(partition)
        return offset

    def revoked():
        """失った割当てのバッファから書き込まない。"""
        for key in tuple(queue):
            remove(key)
        ingestor.owned.clear()
        ingestor.recovery.clear()
        ingestor.raw_recovery.clear()

    try:
        broker.subscribe(sources, assigned, ingestor.after_assign, revoked)
        while True:
            event = broker.poll(poll_seconds)
            if event is not None:
                key = (event.position.topic, event.position.partition)
                size = delivery_size(event)
                while size + bytes_used > MAX_BATCH_BYTES:
                    # 未完了の再配送範囲を切らず、通常の連続 prefix を確定。
                    candidate = next(
                        (
                            name
                            for name in queue
                            if queue[name] and pending[name] is None
                        ),
                        None,
                    )
                    if candidate is None:
                        raise BoundaryError("CDC_IN_FLIGHT_LIMIT")
                    flush(candidate)
                if not queue[key]:
                    pending[key] = ingestor.pending_length(key)
                queue[key].append(event)
                bytes_used += size
                if len(queue[key]) >= (pending[key] or batch_size):
                    flush(key)
            else:
                for key in tuple(queue):
                    if queue[key] and pending[key] is None:
                        flush(key)
    except KeyboardInterrupt:
        _LOG.info("CDC_STOPPED")
    finally:
        broker.close()
