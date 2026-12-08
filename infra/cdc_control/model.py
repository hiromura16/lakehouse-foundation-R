"""CDC制御ストアが扱う、業務行を含まない型と制約。"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from enum import StrEnum

HEX = re.compile(r"[0-9a-f]{64}\Z")
TOKEN = re.compile(r"[A-Za-z0-9_+=./:-]{1,256}\Z")
CAPTURE_ID = re.compile(r"capture-[0-9a-f]{64}\Z")
CODE = re.compile(r"[A-Z][A-Z0-9_]{1,63}\Z")
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")


class ControlError(RuntimeError):
    """値を公開しない、診断コードだけを持つ制御エラー。"""

    def __init__(self, code: str):
        self.code = checked(code, CODE)
        super().__init__(self.code)


def checked(value: str, pattern: re.Pattern[str]) -> str:
    """型・長さ・文字種を検査し、生値を例外に入れない。"""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("CONTROL_METADATA_INVALID")
    return value


def bounded(value: int, minimum: int = 0) -> int:
    """PostgreSQL bigint範囲内の整数だけ受理する。"""
    if type(value) is not int or not minimum <= value < (1 << 63):
        raise ValueError("CONTROL_NUMBER_INVALID")
    return value


def metadata_name(value: str) -> str:
    """DB識別用の名前を長さ制限し、ログへ内容は出さない。"""
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > 512
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("CONTROL_NAME_INVALID")
    return value


class BatchPhase(StrEnum):
    """バッチの外部確定と制御DB記録の段階。"""

    POLLED = "polled"
    RAW_COMMITTED = "raw_committed"
    BRONZE_COMMITTED = "bronze_committed"
    CHECKPOINTED = "checkpointed"
    KAFKA_COMMITTED = "kafka_committed"
    FAILED = "failed"


TRANSITIONS = {
    BatchPhase.POLLED: BatchPhase.RAW_COMMITTED,
    BatchPhase.RAW_COMMITTED: BatchPhase.BRONZE_COMMITTED,
    BatchPhase.BRONZE_COMMITTED: BatchPhase.CHECKPOINTED,
    BatchPhase.CHECKPOINTED: BatchPhase.KAFKA_COMMITTED,
}


@dataclass(frozen=True, slots=True)
class TableProof:
    """永続化先のテーブルUUIDと、確認済みスナップショットID。"""

    table_uuid: str
    snapshot_id: int | None

    def __post_init__(self) -> None:
        """確認証跡に不正なIDを混ぜない。"""
        if not isinstance(self.table_uuid, str):
            raise ValueError("CONTROL_TABLE_UUID_INVALID")
        try:
            canonical = str(uuid.UUID(self.table_uuid))
        except ValueError:
            raise ValueError("CONTROL_TABLE_UUID_INVALID") from None
        if canonical != self.table_uuid:
            raise ValueError("CONTROL_TABLE_UUID_INVALID")
        if self.snapshot_id is not None:
            bounded(self.snapshot_id, minimum=1)


@dataclass(frozen=True, slots=True)
class CheckpointProof:
    """Raw/Bronze永続化を突き合わせる確定時の証跡。"""

    last_lsn: str | None
    raw: TableProof
    bronze: TableProof

    def __post_init__(self) -> None:
        """業務行や任意長文字列の記録を許さない。"""
        if self.last_lsn is not None:
            checked(self.last_lsn, TOKEN)
        if not isinstance(self.raw, TableProof) or not isinstance(
            self.bronze, TableProof
        ):
            raise ValueError("CONTROL_TABLE_PROOF_INVALID")


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """パーティションの最終適用位置（両端を含む）と世代。"""

    source_id: str
    partition: int
    cluster_id: str
    topic_id: str
    offset: int
    last_lsn: str | None
    raw: TableProof | None
    bronze: TableProof | None
    generation: int
    schema_fingerprint: str | None = None
    schema_contract: dict | None = None


@dataclass(frozen=True, slots=True)
class Batch:
    """未完了範囲と外部ストレージに確定した証跡。"""

    batch_id: str
    source_id: str
    partition: int
    generation: int
    first_offset: int
    last_offset: int
    phase: BatchPhase
    raw: TableProof | None
    bronze: TableProof | None


@dataclass(frozen=True, slots=True)
class Source:
    """明示設定に由来するCDCソース。データ行は持たない。"""

    source_id: str
    logical_server: str
    database: str
    schema: str
    table: str
    topic: str
    cluster_id: str
    topic_id: str
    primary_key: tuple[str, ...]
    current_state: bool
    capture_generation: str

    def __post_init__(self) -> None:
        """名前と主キー契約を有界に保つ。"""
        checked(self.source_id, HEX)
        checked(self.capture_generation, CAPTURE_ID)
        checked(self.cluster_id, TOKEN)
        checked(self.topic_id, TOKEN)
        for value in (
            self.logical_server,
            self.database,
            self.schema,
            self.table,
            self.topic,
        ):
            metadata_name(value)
        if (
            not isinstance(self.primary_key, tuple)
            or len(self.primary_key) > 32
            or any(not isinstance(k, str) for k in self.primary_key)
            or len(set(self.primary_key)) != len(self.primary_key)
            or type(self.current_state) is not bool
            or (self.current_state and not self.primary_key)
        ):
            raise ValueError("CONTROL_KEY_INVALID")
        for field in self.primary_key:
            metadata_name(field)


def batch_key(source_id: str, partition: int, first: int, last: int) -> str:
    """同じ登録ソース・パーティション・範囲を決定的に識別する。"""
    values = [
        checked(source_id, HEX),
        bounded(partition),
        bounded(first),
        bounded(last),
    ]
    if partition >= 1 << 31 or first > last:
        raise ValueError("CONTROL_OFFSET_RANGE_INVALID")
    return hashlib.sha256(json.dumps(values).encode("ascii")).hexdigest()


def parse_schema_contract(fields: dict) -> str:
    """列名と型の指紋・null許可だけを保持し、業務行は拒否する。"""
    if not isinstance(fields, dict) or len(fields) > 1024:
        raise ValueError("CONTROL_SCHEMA_CONTRACT_INVALID")
    for k, v in fields.items():
        metadata_name(k)
        if (
            not isinstance(v, dict)
            or set(v) != {"type_fingerprint", "nullable"}
            or type(v["nullable"]) is not bool
        ):
            raise ValueError("CONTROL_SCHEMA_CONTRACT_INVALID")
        checked(v["type_fingerprint"], HEX)
    encoded = json.dumps(fields, ensure_ascii=False, sort_keys=True)
    if len(encoded.encode("utf-8")) > 256 * 1024:
        raise ValueError("CONTROL_SCHEMA_CONTRACT_INVALID")
    return encoded
