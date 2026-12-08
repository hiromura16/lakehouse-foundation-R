"""PostgreSQL専用制御DBへの、世代確認付きの変更経路。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from infra.cdc_control.model import (
    CAPTURE_ID,
    CODE,
    HEX,
    TOKEN,
    TRANSITIONS,
    Batch,
    BatchPhase,
    Checkpoint,
    CheckpointProof,
    ControlError,
    Source,
    TableProof,
    batch_key,
    bounded,
    checked,
    parse_schema_contract,
)

_CONNECTION_LOST = {"08000", "08003", "08006", "57P01", "57P02", "57P03"}
_WRITER_LOCK_ID = 203608260175209
_CP_FIELDS = (
    "source_id, partition, cluster_id, topic_id, applied_offset, last_lsn, "
    "raw_table_uuid, raw_snapshot_id, bronze_table_uuid, bronze_snapshot_id, "
    "generation,schema_fingerprint,schema_contract"
)
_BATCH_FIELDS = (
    "batch_id, source_id, partition, generation, first_offset, last_offset, "
    "phase, raw_table_uuid, raw_snapshot_id, bronze_table_uuid, "
    "bronze_snapshot_id"
)
_SOURCE_FIELDS = (
    "source_id, logical_server, source_database, source_schema, source_table, "
    "topic, cluster_id, topic_id, primary_key, current_state, "
    "capture_generation, schema_fingerprint, schema_contract, status"
)


def _proof(table_uuid: Any, snapshot_id: int | None) -> TableProof | None:
    return (
        None
        if table_uuid is None
        else TableProof(str(table_uuid), snapshot_id)
    )


def _checkpoint(row: tuple) -> Checkpoint:
    return Checkpoint(
        *row[:6], _proof(*row[6:8]), _proof(*row[8:10]), row[10], *row[11:]
    )


def _batch(row: tuple) -> Batch:
    return Batch(
        *row[:6], BatchPhase(row[6]), _proof(*row[7:9]), _proof(*row[9:11])
    )


def _partition(partition: int) -> int:
    if bounded(partition) >= 1 << 31:
        raise ValueError("CONTROL_PARTITION_INVALID")
    return partition


@dataclass(frozen=True, slots=True)
class SourceState:
    """登録されたソースと、最後に受理した列契約の指紋。"""

    source: Source
    schema_fingerprint: str | None
    schema_contract: dict | None
    status: str


def _source(row: tuple) -> SourceState:
    return SourceState(
        Source(*row[:8], tuple(row[8]), row[9], row[10]),
        row[11],
        row[12],
        row[13],
    )


@dataclass(frozen=True, slots=True)
class ReplayRun:
    """履歴の保存値と現世代から見た観測結果を区別する。"""

    replay_id: str
    generation: int
    first_offset: int
    last_offset: int
    pending_batch_id: str | None
    status: str
    observed_status: str
    reason_code: str | None


class WriterGuard:
    """外部書込み前に、専用セッションが継続中と確認する。"""

    def __init__(self, connect: Any):
        self._conn = connect
        self._held = True

    def assert_held(self) -> None:
        """切断されたセッションを黙って再接続しない。"""
        if not self._held or self._conn.closed:
            raise ControlError("CONTROL_WRITER_LOCK_LOST")
        try:
            result = self._conn.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks "
                "WHERE locktype = 'advisory' AND granted "
                "AND pid = pg_catalog.pg_backend_pid() AND objsubid = 1 "
                "AND classid::bigint = %s AND objid::bigint = %s)",
                (_WRITER_LOCK_ID >> 32, _WRITER_LOCK_ID & 0xFFFFFFFF),
            ).fetchone()
        except Exception:
            raise ControlError("CONTROL_WRITER_LOCK_LOST") from None
        if result != (True,):
            raise ControlError("CONTROL_WRITER_LOCK_LOST")

    def retire(self) -> None:
        """コンテキスト終了後の誤使用を拒否する。"""
        self._held = False


def _schema_change(
    change: tuple[str | None, str, dict] | None,
) -> tuple[str | None, str, str] | None:
    if change is None:
        return None
    expected, fingerprint, fields = change
    if expected is not None:
        checked(expected, HEX)
    return expected, checked(fingerprint, HEX), parse_schema_contract(fields)


class PostgresControlStore:
    """業務payloadを受け取らない、CDC制御専用の永続化アダプター。"""

    def __init__(self, connect: Callable[[], Any]):
        self._connect = connect

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        """ドライバ例外から、接続先や値をログ・例外へ漏らさない。"""
        try:
            with self._connect() as conn, conn.transaction():
                yield conn
        except (ValueError, ControlError):
            raise
        except Exception as exc:
            if getattr(exc, "sqlstate", None) in _CONNECTION_LOST:
                raise ControlError("CONTROL_DB_UNAVAILABLE") from None
            raise ControlError("CONTROL_DB_OPERATION_FAILED") from None

    @contextmanager
    def writer_lock(self) -> Iterator[WriterGuard]:
        """同一制御DBを使う協調ライター同士の共通排他を取る。

        PostgreSQLのセッション排他はIceberg側の競合検査を置換しない。
        """
        try:
            conn = self._connect()
        except Exception:
            raise ControlError("CONTROL_WRITER_LOCK_FAILED") from None
        try:
            conn.autocommit = True
            try:
                row = conn.execute(
                    "SELECT pg_catalog.pg_try_advisory_lock(%s::bigint)",
                    (_WRITER_LOCK_ID,),
                ).fetchone()
            except Exception:
                raise ControlError("CONTROL_WRITER_LOCK_FAILED") from None
            if row != (True,):
                raise ControlError("CONTROL_WRITER_BUSY")
            guard = WriterGuard(conn)
            try:
                yield guard
            finally:
                guard.retire()
        finally:
            conn.close()

    def register_source(self, source: Source) -> SourceState:
        """再実行時は同一契約のみ受理する。自動上書きはしない。"""
        with self._tx() as c:
            c.execute(
                "INSERT INTO cdc_control.cdc_sources ("
                "source_id,logical_server,source_database,source_schema,"
                "source_table,topic,cluster_id,topic_id,primary_key,"
                "current_state,capture_generation) VALUES "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT DO NOTHING",
                (
                    source.source_id,
                    source.logical_server,
                    source.database,
                    source.schema,
                    source.table,
                    source.topic,
                    source.cluster_id,
                    source.topic_id,
                    list(source.primary_key),
                    source.current_state,
                    source.capture_generation,
                ),
            )
            row = c.execute(
                f"SELECT {_SOURCE_FIELDS} FROM cdc_control.cdc_sources "
                "WHERE source_id=%s",
                (source.source_id,),
            ).fetchone()
            if row is None or _source(row).source != source:
                raise ControlError("CONTROL_SOURCE_IDENTITY_CHANGED")
            return _source(row)

    def load_source(self, source_id: str) -> SourceState | None:
        """登録内容と直近スキーマの照合情報を返す。"""
        with self._tx() as c:
            row = c.execute(
                f"SELECT {_SOURCE_FIELDS} FROM cdc_control.cdc_sources "
                "WHERE source_id=%s",
                (checked(source_id, HEX),),
            ).fetchone()
            return _source(row) if row is not None else None

    def update_source_schema(
        self,
        source_id: str,
        partition: int,
        generation: int,
        expected_fingerprint: str | None,
        new_fingerprint: str,
        fields: dict,
    ) -> None:
        """旧指紋と世代が一致したときだけ列契約を更新する。"""
        if expected_fingerprint is not None:
            checked(expected_fingerprint, HEX)
        checked(new_fingerprint, HEX)
        contract = parse_schema_contract(fields)
        with self._tx() as c:
            self._require_generation(c, source_id, partition, generation)
            self._update_schema(
                c,
                source_id,
                expected_fingerprint,
                new_fingerprint,
                contract,
            )

    def _update_schema(
        self,
        c: Any,
        source_id: str,
        expected: str | None,
        fingerprint: str,
        contract: str,
    ) -> None:
        cur = c.execute(
            "UPDATE cdc_control.cdc_sources "
            "SET schema_fingerprint=%s,schema_contract=%s::jsonb,"
            "updated_at=statement_timestamp() "
            "WHERE source_id=%s AND status='active' "
            "AND schema_fingerprint IS NOT DISTINCT FROM %s",
            (fingerprint, contract, source_id, expected),
        )
        if cur.rowcount != 1:
            raise ControlError("CONTROL_SCHEMA_CHANGED")

    def load_checkpoint(
        self, source_id: str, partition: int
    ) -> Checkpoint | None:
        """未登録パーティションはNoneを返す。"""
        with self._tx() as c:
            return self._read_checkpoint(c, source_id, partition)

    def _read_checkpoint(
        self,
        c: Any,
        source_id: str,
        partition: int,
        *,
        lock: bool = False,
    ) -> Checkpoint | None:
        suffix = " FOR UPDATE" if lock else ""
        row = c.execute(
            f"SELECT {_CP_FIELDS} FROM cdc_control.cdc_partition_checkpoints "
            f"WHERE source_id=%s AND partition=%s{suffix}",
            (checked(source_id, HEX), _partition(partition)),
        ).fetchone()
        return _checkpoint(row) if row is not None else None

    def _require_generation(
        self,
        c: Any,
        source_id: str,
        partition: int,
        generation: int,
        *,
        active: bool = True,
    ) -> Checkpoint:
        bounded(generation, 1)
        # すべての変更でロール/世代に先立ちsourceを同じ順番でロックする。
        source = c.execute(
            "SELECT status FROM cdc_control.cdc_sources "
            "WHERE source_id=%s FOR UPDATE",
            (checked(source_id, HEX),),
        ).fetchone()
        cp = self._read_checkpoint(c, source_id, partition, lock=True)
        if cp is None or cp.generation != generation:
            raise ControlError("CONTROL_STALE_GENERATION")
        if active and source != ("active",):
            raise ControlError("CONTROL_SOURCE_NOT_ACTIVE")
        return cp

    def claim_generation(
        self,
        source_id: str,
        partition: int,
        cluster_id: str,
        topic_id: str,
        initial_applied_offset: int,
    ) -> Checkpoint:
        """正式に照合したときだけ別世代へ移行し、旧更新を止める。"""
        checked(source_id, HEX)
        _partition(partition)
        checked(cluster_id, TOKEN)
        checked(topic_id, TOKEN)
        bounded(initial_applied_offset, -1)
        with self._tx() as c:
            source = c.execute(
                "SELECT cluster_id,topic_id,status "
                "FROM cdc_control.cdc_sources "
                "WHERE source_id=%s FOR UPDATE",
                (source_id,),
            ).fetchone()
            if source is None or source[2] != "active":
                raise ControlError("CONTROL_SOURCE_NOT_ACTIVE")
            if source[:2] != (cluster_id, topic_id):
                raise ControlError("CONTROL_TOPIC_IDENTITY_CHANGED")
            row = c.execute(
                "INSERT INTO cdc_control.cdc_partition_checkpoints AS cp "
                "(source_id,partition,cluster_id,topic_id,applied_offset,"
                "generation) VALUES (%s,%s,%s,%s,%s,1) "
                "ON CONFLICT (source_id,partition) DO UPDATE "
                "SET generation=cp.generation+1,"
                "updated_at=statement_timestamp() "
                "WHERE cp.cluster_id=EXCLUDED.cluster_id "
                "AND cp.topic_id=EXCLUDED.topic_id "
                f"RETURNING {_CP_FIELDS}",
                (
                    source_id,
                    partition,
                    cluster_id,
                    topic_id,
                    initial_applied_offset,
                ),
            ).fetchone()
            if row is None:
                raise ControlError("CONTROL_TOPIC_IDENTITY_CHANGED")
            cp = _checkpoint(row)
            c.execute(
                "UPDATE cdc_control.cdc_ingest_batches "
                "SET generation=%s,updated_at=statement_timestamp() "
                "WHERE source_id=%s AND partition=%s "
                "AND phase <> 'kafka_committed'",
                (cp.generation, source_id, partition),
            )
            # 旧世代のバッチ再開記録のみ。外部の成功・失敗は推測しない。
            c.execute(
                "UPDATE cdc_control.cdc_replay_runs "
                "SET status='interrupted',"
                "reason_code='CDC_REPLAY_TERMINAL_UNVERIFIED',"
                "finished_at=statement_timestamp() WHERE source_id=%s "
                "AND partition=%s AND generation<%s AND status='running' "
                "AND pending_batch_id IS NOT NULL",
                (source_id, partition, cp.generation),
            )
            return cp

    def load_pending(self, source_id: str, partition: int) -> Batch | None:
        """Kafka確認前のバッチを取得し、再開処理から参照できるようにする。"""
        with self._tx() as c:
            return self._pending(c, source_id, partition)

    def _pending(self, c: Any, source_id: str, partition: int) -> Batch | None:
        row = c.execute(
            f"SELECT {_BATCH_FIELDS} FROM cdc_control.cdc_ingest_batches "
            "WHERE source_id=%s AND partition=%s "
            "AND phase <> 'kafka_committed'",
            (checked(source_id, HEX), _partition(partition)),
        ).fetchone()
        return _batch(row) if row is not None else None

    def begin_batch(
        self,
        source_id: str,
        partition: int,
        generation: int,
        first_offset: int,
        last_offset: int,
    ) -> Batch:
        """別バッチの再開前に新たな範囲を暗黙に開始しない。"""
        key = batch_key(source_id, partition, first_offset, last_offset)
        with self._tx() as c:
            cp = self._require_generation(c, source_id, partition, generation)
            old = self._pending(c, source_id, partition)
            if old is not None:
                if old.batch_id != key or old.phase is BatchPhase.FAILED:
                    raise ControlError("CONTROL_BATCH_INCOMPLETE")
                return old
            if first_offset <= cp.offset:
                raise ControlError("CONTROL_CHECKPOINT_REGRESSION")
            row = c.execute(
                "INSERT INTO cdc_control.cdc_ingest_batches "
                "(batch_id,source_id,partition,generation,first_offset,"
                "last_offset,phase) VALUES (%s,%s,%s,%s,%s,%s,'polled') "
                f"RETURNING {_BATCH_FIELDS}",
                (
                    key,
                    source_id,
                    partition,
                    generation,
                    first_offset,
                    last_offset,
                ),
            ).fetchone()
            return _batch(row)

    def _load_batch_fenced(
        self, c: Any, batch_id: str, generation: int
    ) -> Batch:
        row = c.execute(
            f"SELECT {_BATCH_FIELDS} FROM cdc_control.cdc_ingest_batches "
            "WHERE batch_id=%s",
            (checked(batch_id, HEX),),
        ).fetchone()
        if row is None:
            raise ControlError("CONTROL_BATCH_NOT_FOUND")
        batch = _batch(row)
        self._require_generation(
            c, batch.source_id, batch.partition, generation
        )
        row = c.execute(
            f"SELECT {_BATCH_FIELDS} FROM cdc_control.cdc_ingest_batches "
            "WHERE batch_id=%s FOR UPDATE",
            (batch_id,),
        ).fetchone()
        if row is None or row[3] != generation:
            raise ControlError("CONTROL_STALE_GENERATION")
        return _batch(row)

    def advance_batch(
        self,
        batch_id: str,
        generation: int,
        expected: BatchPhase,
        next_phase: BatchPhase,
        proof: TableProof | None = None,
    ) -> Batch:
        """期待段階と対応する書込み証跡が揃った場合だけ進める。"""
        if (
            not isinstance(next_phase, BatchPhase)
            or TRANSITIONS.get(expected) != next_phase
            or next_phase is BatchPhase.CHECKPOINTED
        ):
            raise ControlError("CONTROL_PHASE_INVALID")
        if next_phase in (
            BatchPhase.RAW_COMMITTED,
            BatchPhase.BRONZE_COMMITTED,
        ):
            if not isinstance(proof, TableProof) or (
                next_phase is BatchPhase.RAW_COMMITTED
                and proof.snapshot_id is None
            ):
                raise ControlError("CONTROL_TABLE_PROOF_REQUIRED")
        elif proof is not None:
            raise ControlError("CONTROL_PHASE_INVALID")
        with self._tx() as c:
            batch = self._load_batch_fenced(c, batch_id, generation)
            if batch.phase != expected:
                raise ControlError("CONTROL_PHASE_INVALID")
            if next_phase is BatchPhase.RAW_COMMITTED:
                raw, bronze = proof, batch.bronze
            elif next_phase is BatchPhase.BRONZE_COMMITTED:
                raw, bronze = batch.raw, proof
            else:
                raw, bronze = batch.raw, batch.bronze
            row = c.execute(
                "UPDATE cdc_control.cdc_ingest_batches SET phase=%s,"
                "raw_table_uuid=%s,raw_snapshot_id=%s,bronze_table_uuid=%s,"
                "bronze_snapshot_id=%s,updated_at=statement_timestamp() "
                "WHERE batch_id=%s "
                f"RETURNING {_BATCH_FIELDS}",
                (
                    next_phase,
                    raw.table_uuid if raw else None,
                    raw.snapshot_id if raw else None,
                    bronze.table_uuid if bronze else None,
                    bronze.snapshot_id if bronze else None,
                    batch_id,
                ),
            ).fetchone()
            if next_phase is BatchPhase.KAFKA_COMMITTED:
                c.execute(
                    "UPDATE cdc_control.cdc_failures "
                    "SET resolved_at=statement_timestamp() "
                    "WHERE batch_id=%s AND resolved_at IS NULL AND retryable",
                    (batch_id,),
                )
            return _batch(row)

    def checkpoint_batch(
        self,
        batch_id: str,
        generation: int,
        receipt: CheckpointProof,
        *,
        schema_update: tuple[str | None, str, dict] | None = None,
        partition_schema_update: tuple[str | None, str, dict] | None = None,
    ) -> Checkpoint:
        """位置とバッチ段階を単一のPostgreSQLトランザクションで確定。"""
        if not isinstance(receipt, CheckpointProof):
            raise ControlError("CONTROL_TABLE_PROOF_REQUIRED")
        contract = _schema_change(schema_update)
        partition_contract = _schema_change(partition_schema_update)
        with self._tx() as c:
            batch = self._load_batch_fenced(c, batch_id, generation)
            old = self._read_checkpoint(c, batch.source_id, batch.partition)
            if (
                batch.phase is not BatchPhase.BRONZE_COMMITTED
                or batch.raw != receipt.raw
                or batch.bronze != receipt.bronze
                or old is None
                or old.offset >= batch.last_offset
                or (old.raw and old.raw.table_uuid != receipt.raw.table_uuid)
                or (
                    old.bronze
                    and old.bronze.table_uuid != receipt.bronze.table_uuid
                )
            ):
                raise ControlError("CONTROL_CHECKPOINT_PROOF_MISMATCH")
            if partition_contract is not None and (
                old.schema_fingerprint != partition_contract[0]
            ):
                raise ControlError("CONTROL_PARTITION_SCHEMA_CHANGED")
            row = c.execute(
                "UPDATE cdc_control.cdc_partition_checkpoints SET "
                "applied_offset=%s,last_lsn=%s,raw_table_uuid=%s,"
                "raw_snapshot_id=%s,bronze_table_uuid=%s,"
                "bronze_snapshot_id=%s,"
                "schema_fingerprint=COALESCE(%s,schema_fingerprint),"
                "schema_contract=COALESCE(%s::jsonb,schema_contract),"
                "updated_at=statement_timestamp() "
                "WHERE source_id=%s AND partition=%s AND generation=%s "
                f"RETURNING {_CP_FIELDS}",
                (
                    batch.last_offset,
                    receipt.last_lsn or old.last_lsn,
                    receipt.raw.table_uuid,
                    receipt.raw.snapshot_id,
                    receipt.bronze.table_uuid,
                    receipt.bronze.snapshot_id,
                    partition_contract[1] if partition_contract else None,
                    partition_contract[2] if partition_contract else None,
                    batch.source_id,
                    batch.partition,
                    generation,
                ),
            ).fetchone()
            if row is None:
                raise ControlError("CONTROL_STALE_GENERATION")
            if contract is not None:
                self._update_schema(c, batch.source_id, *contract)
            c.execute(
                "UPDATE cdc_control.cdc_ingest_batches "
                "SET phase='checkpointed',"
                "updated_at=statement_timestamp() WHERE batch_id=%s",
                (batch_id,),
            )
            return _checkpoint(row)

    def record_identity_conflict(
        self,
        source_id: str,
        partition: int,
        expected_cluster_id: str,
        expected_topic_id: str,
        observed_cluster_id: str,
        observed_topic_id: str,
    ) -> None:
        """保存済みソースの同定を再確認し、不一致を型通りに停止する。"""
        expected = (
            checked(expected_cluster_id, TOKEN),
            checked(expected_topic_id, TOKEN),
        )
        observed = (
            checked(observed_cluster_id, TOKEN),
            checked(observed_topic_id, TOKEN),
        )
        if expected == observed:
            raise ControlError("CONTROL_IDENTITY_CONFLICT_NOT_OBSERVED")
        with self._tx() as c:
            row = c.execute(
                "SELECT cluster_id,topic_id,status "
                "FROM cdc_control.cdc_sources WHERE source_id=%s FOR UPDATE",
                (checked(source_id, HEX),),
            ).fetchone()
            if row is None or row[:2] != expected:
                raise ControlError("CONTROL_IDENTITY_CONFLICT_UNPROVEN")
            cp = self._read_checkpoint(c, source_id, partition, lock=True)
            if cp is None or (cp.cluster_id, cp.topic_id) != expected:
                raise ControlError("CONTROL_IDENTITY_CONFLICT_UNPROVEN")
            if row[2] == "blocked":
                return
            if row[2] != "active":
                raise ControlError("CONTROL_SOURCE_NOT_ACTIVE")
            # 変更先のIDは保存せず、当初のID・世代・位置を残す。
            self._block(
                c,
                source_id,
                partition,
                cp.generation,
                "CONTROL_TOPIC_IDENTITY_CHANGED",
            )

    def record_capture_conflict(
        self,
        source_id: str,
        partition: int,
        expected_generation: str,
        observed_generation: str,
    ) -> None:
        """承認時のcapture世代と異なる配送を、値を伏せて停止する。"""
        checked(expected_generation, CAPTURE_ID)
        checked(observed_generation, CAPTURE_ID)
        if expected_generation == observed_generation:
            raise ControlError("CONTROL_IDENTITY_CONFLICT_NOT_OBSERVED")
        with self._tx() as c:
            row = c.execute(
                "SELECT capture_generation,status "
                "FROM cdc_control.cdc_sources WHERE source_id=%s FOR UPDATE",
                (checked(source_id, HEX),),
            ).fetchone()
            if row is None or row[0] != expected_generation:
                raise ControlError("CONTROL_IDENTITY_CONFLICT_UNPROVEN")
            cp = self._read_checkpoint(c, source_id, partition, lock=True)
            if cp is None:
                raise ControlError("CONTROL_IDENTITY_CONFLICT_UNPROVEN")
            if row[1] == "blocked":
                return
            if row[1] != "active":
                raise ControlError("CONTROL_SOURCE_NOT_ACTIVE")
            self._block(
                c,
                source_id,
                partition,
                cp.generation,
                "CAPTURE_GENERATION_CHANGED",
            )

    def block_source(
        self,
        source_id: str,
        partition: int,
        generation: int,
        code: str,
    ) -> None:
        """世代を再確認して固定診断コードを永続化する。"""
        checked(code, CODE)
        with self._tx() as c:
            self._require_generation(c, source_id, partition, generation)
            self._block(c, source_id, partition, generation, code)

    def _block(
        self,
        c: Any,
        source_id: str,
        partition: int,
        generation: int,
        code: str,
    ) -> None:
        c.execute(
            "UPDATE cdc_control.cdc_sources SET status='blocked',"
            "updated_at=statement_timestamp() WHERE source_id=%s",
            (source_id,),
        )
        c.execute(
            "INSERT INTO cdc_control.cdc_source_blocks "
            "(source_id,partition,generation,reason_code) "
            "VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (source_id) DO UPDATE "
            "SET partition=EXCLUDED.partition,"
            "generation=EXCLUDED.generation,reason_code=EXCLUDED.reason_code,"
            "blocked_at=statement_timestamp(),resolved_at=NULL",
            (source_id, partition, generation, code),
        )

    def record_failure(
        self,
        batch_id: str,
        generation: int,
        stage: BatchPhase,
        code: str,
        retryable: bool,
    ) -> None:
        """再試行可能な失敗は確定済み段階を残し、それ以外は停止する。"""
        checked(code, CODE)
        if stage not in TRANSITIONS or type(retryable) is not bool:
            raise ControlError("CONTROL_PHASE_INVALID")
        with self._tx() as c:
            batch = self._load_batch_fenced(c, batch_id, generation)
            if batch.phase != stage:
                raise ControlError("CONTROL_PHASE_INVALID")
            c.execute(
                "INSERT INTO cdc_control.cdc_failures "
                "(batch_id,phase,generation,reason_code,retryable) "
                "VALUES (%s,%s,%s,%s,%s)",
                (batch_id, stage, generation, code, retryable),
            )
            if not retryable:
                c.execute(
                    "UPDATE cdc_control.cdc_ingest_batches SET phase='failed',"
                    "updated_at=statement_timestamp() WHERE batch_id=%s",
                    (batch_id,),
                )
                self._block(
                    c, batch.source_id, batch.partition, generation, code
                )

    def load_replay_runs(
        self,
        source_id: str,
        partition: int,
        *,
        limit: int = 100,
    ) -> list[ReplayRun]:
        """世代を失った未完了の操作を、成功扱いせず読み取り表示する。"""
        if bounded(limit, 1) > 1000:
            raise ControlError("CONTROL_REPLAY_LIMIT_INVALID")
        checked(source_id, HEX)
        _partition(partition)
        with self._tx() as c:
            rows = c.execute(
                "SELECT r.replay_id,r.generation,r.first_offset,r.last_offset,"
                "r.pending_batch_id,r.status, "
                "CASE WHEN r.status='running' AND r.generation<cp.generation "
                "THEN 'unverified' ELSE r.status END, "
                "CASE WHEN r.status='running' AND r.generation<cp.generation "
                "THEN 'CDC_REPLAY_TERMINAL_UNVERIFIED' ELSE r.reason_code END "
                "FROM cdc_control.cdc_replay_runs AS r "
                "JOIN cdc_control.cdc_partition_checkpoints AS cp "
                "USING (source_id,partition) WHERE r.source_id=%s "
                "AND r.partition=%s ORDER BY r.started_at DESC,r.replay_id "
                "LIMIT %s",
                (source_id, partition, limit),
            ).fetchall()
            return [ReplayRun(*row) for row in rows]

    def begin_replay(
        self,
        replay_id: str,
        source_id: str,
        partition: int,
        generation: int,
        first_offset: int,
        last_offset: int,
        *,
        pending_batch_id: str | None = None,
    ) -> None:
        """運用上承認した範囲を記録し、位置そのものは変更しない。"""
        checked(replay_id, HEX)
        batch_key(source_id, partition, first_offset, last_offset)
        with self._tx() as c:
            cp = self._require_generation(
                c, source_id, partition, generation, active=False
            )
            if pending_batch_id is not None:
                checked(pending_batch_id, HEX)
                pending = self._pending(c, source_id, partition)
                if (
                    pending is None
                    or pending.batch_id != pending_batch_id
                    or pending.generation != generation
                    or pending.first_offset != first_offset
                    or pending.last_offset != last_offset
                    or pending.phase
                    not in (
                        BatchPhase.RAW_COMMITTED,
                        BatchPhase.BRONZE_COMMITTED,
                        BatchPhase.CHECKPOINTED,
                    )
                ):
                    raise ControlError("CONTROL_REPLAY_PENDING_MISMATCH")
            elif last_offset > cp.offset:
                raise ControlError("CONTROL_REPLAY_OUTSIDE_CHECKPOINT")
            c.execute(
                "INSERT INTO cdc_control.cdc_replay_runs "
                "(replay_id,source_id,partition,generation,first_offset,"
                "last_offset,pending_batch_id,status) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,'running')",
                (
                    replay_id,
                    source_id,
                    partition,
                    generation,
                    first_offset,
                    last_offset,
                    pending_batch_id,
                ),
            )

    def finish_replay(
        self,
        replay_id: str,
        source_id: str,
        partition: int,
        generation: int,
        *,
        reason_code: str | None = None,
    ) -> None:
        """リプレイ履歴だけを完了または停止にし、offsetには触れない。"""
        checked(replay_id, HEX)
        if reason_code is not None:
            checked(reason_code, CODE)
        with self._tx() as c:
            self._require_generation(
                c, source_id, partition, generation, active=False
            )
            cur = c.execute(
                "UPDATE cdc_control.cdc_replay_runs SET status=%s,"
                "reason_code=%s,finished_at=statement_timestamp() "
                "WHERE replay_id=%s AND source_id=%s AND partition=%s AND "
                "generation=%s AND status='running'",
                (
                    "blocked" if reason_code else "complete",
                    reason_code,
                    replay_id,
                    source_id,
                    partition,
                    generation,
                ),
            )
            if cur.rowcount != 1:
                raise ControlError("CONTROL_REPLAY_NOT_RUNNING")
