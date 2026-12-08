"""選択済みの SQL Server ソースと Kafka 配送を共通 CDC 契約へ変換する。"""

import hashlib
import json
import re
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import dataclass
from decimal import Decimal

_MAX_I64 = (1 << 63) - 1
_LSN = re.compile(r"[0-9a-f]{8}:[0-9a-f]{8}:[0-9a-f]{4}", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,256}", re.ASCII)


CAPTURE_HEADER = "x-foundation-cdc-generation"
_CAPTURE_MARKER = re.compile(r"capture-[a-f0-9]{64}", re.ASCII)
MAX_RECORD_BYTES = 16 * 1024 * 1024
MAX_BATCH_BYTES = 32 * 1024 * 1024
DELIVERY_OVERHEAD_BYTES = 1024


def delivery_size(delivery):
    """読み込み中データと配送料の小さな固定枠の合計。"""
    return (
        len(delivery.key or b"")
        + len(delivery.value or b"")
        + sum(len(item or b"") for item in delivery.capture_headers)
        + DELIVERY_OVERHEAD_BYTES
    )


class Rejected(ValueError):
    """原本を隔離して記録する際の、値を含まない固定理由。"""


class BoundaryError(RuntimeError):
    """安全な続行を証明できないときの、値を含まない停止理由。"""


def _canonical(value):
    """JSON の数値精度を保ち、オブジェクトの順序を正規化する。"""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("invalid_json_number")
        return str(value)
    if isinstance(value, dict):
        pairs = [
            _canonical(key) + ":" + _canonical(value[key])
            for key in sorted(value)
        ]
        return "{" + ",".join(pairs) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical(item) for item in value) + "]"
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, separators=(",", ":")
    )


def canonical_json(value):
    """安定した JSON 表現を返す。"""
    try:
        return _canonical(value)
    except (ValueError, TypeError, RecursionError):
        raise Rejected("INVALID_JSON_VALUE") from None


def _unique(pairs):
    """重複キーのある JSON を暗黙に受理しない。"""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_json_key")
        obj[key] = value
    return obj


def _nonfinite(_value):
    """JSON 標準外の数値を拒否する。"""
    raise ValueError("invalid_json_number")


def _read_json(value):
    """配送原本とは別に JSON の解釈結果を得る。"""
    try:
        return json.loads(
            value.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique,
            parse_float=Decimal,
            parse_constant=_nonfinite,
        )
    except (AttributeError, ValueError, TypeError, RecursionError):
        raise Rejected("INVALID_JSON") from None


def _identifier(value):
    """文字種を固定せず、SQL Server の単体識別子を検査する。"""
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 128
        and all(ch.isprintable() for ch in value)
    )


@dataclass(frozen=True)
class Source:
    """外部の対象表契約で選択されたソース。"""

    logical_server: str
    database: str
    schema: str
    table: str
    primary_key: tuple[str, ...]
    current_state: bool
    topic: str
    capture_generation: str

    def __post_init__(self):
        """不正な対象や主キー設定を入出力前に拒否する。"""
        identity = (
            self.logical_server,
            self.database,
            self.schema,
            self.table,
        )
        if not all(_identifier(item) for item in identity):
            raise BoundaryError("INVALID_SOURCE_IDENTIFIER")
        if (
            not isinstance(self.topic, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,249}", self.topic)
            or self.topic in {".", ".."}
        ):
            raise BoundaryError("INVALID_SOURCE_TOPIC")
        if not isinstance(
            self.capture_generation, str
        ) or not _CAPTURE_MARKER.fullmatch(self.capture_generation):
            raise BoundaryError("CAPTURE_ATTESTATION_REQUIRED")
        if (
            type(self.current_state) is not bool
            or not isinstance(self.primary_key, tuple)
            or not all(_identifier(x) for x in self.primary_key)
            or len({x.casefold() for x in self.primary_key})
            != len(self.primary_key)
            or (self.current_state and not self.primary_key)
        ):
            raise BoundaryError("INVALID_PRIMARY_KEY_CONTRACT")

    @property
    def source_id(self):
        """表示名に依存しない固定長のソース識別子を返す。"""
        data = [self.logical_server, self.database, self.schema, self.table]
        return hashlib.sha256(canonical_json(data).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Position:
    """ブローカーの実識別子と1件の配送位置。"""

    cluster_id: str
    topic_id: str
    topic: str
    partition: int
    offset: int

    def __post_init__(self):
        """不明な識別子や未確定位置を保存しない。"""
        if (
            not all(
                isinstance(item, str)
                and _TOKEN.fullmatch(item)
                and item != "AAAAAAAAAAAAAAAAAAAAAA"
                for item in (self.cluster_id, self.topic_id)
            )
            or not isinstance(self.topic, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,249}", self.topic)
            or type(self.partition) is not int
            or not 0 <= self.partition < 1 << 31
            or type(self.offset) is not int
            or not 0 <= self.offset < _MAX_I64
        ):
            raise BoundaryError("INVALID_KAFKA_POSITION")

    @property
    def event_id(self):
        """クラスタと Topic の実体まで含めて配送を識別する。"""
        parts = [self.cluster_id, self.topic_id, self.partition, self.offset]
        return hashlib.sha256(
            canonical_json(parts).encode("ascii")
        ).hexdigest()

    def columns(self):
        """各履歴表で共有する配送情報を得る。"""
        return {
            "event_id": self.event_id,
            "kafka_cluster_id": self.cluster_id,
            "kafka_topic": self.topic,
            "kafka_topic_id": self.topic_id,
            "kafka_partition": self.partition,
            "kafka_offset": self.offset,
        }


@dataclass(frozen=True)
class Delivery:
    """Kafka の null と空バイト列を区別した配送原本。"""

    position: Position
    key: bytes | None
    value: bytes | None
    received_at_ms: int
    capture_headers: tuple[bytes | None, ...] = ()

    def __post_init__(self):
        """配送の型とサイズの上限を検証する。"""
        if (
            not isinstance(self.position, Position)
            or any(
                x is not None and not isinstance(x, bytes)
                for x in (self.key, self.value)
            )
            or not isinstance(self.capture_headers, tuple)
            or len(self.capture_headers) > 32
            or any(
                item is not None and not isinstance(item, bytes)
                for item in self.capture_headers
            )
            or type(self.received_at_ms) is not int
            or not 0 <= self.received_at_ms <= _MAX_I64
        ):
            raise BoundaryError("INVALID_DELIVERY")
        if delivery_size(self) - DELIVERY_OVERHEAD_BYTES > MAX_RECORD_BYTES:
            raise BoundaryError("DELIVERY_TOO_LARGE")

    def capture_proof(self, source):
        """Connect が配送した単一の DBA 承認世代を照合する。"""
        if not self.capture_headers:
            raise BoundaryError("CAPTURE_ATTESTATION_MISSING")
        if len(self.capture_headers) != 1:
            raise BoundaryError("CAPTURE_ATTESTATION_AMBIGUOUS")
        if self.capture_headers[0] != source.capture_generation.encode(
            "ascii"
        ):
            raise BoundaryError("CAPTURE_GENERATION_CHANGED")

    def raw_row(self, source_id):
        """不変の配送原本の行を返す。"""
        return {
            **self.position.columns(),
            "source_id": source_id,
            "key_bytes": self.key,
            "value_bytes": self.value,
            "is_tombstone": self.value is None,
            "received_at_ms": self.received_at_ms,
            "capture_headers_json": canonical_json(
                [
                    b64encode(item).decode("ascii")
                    if item is not None
                    else None
                    for item in self.capture_headers
                ]
            ),
        }

    def quarantine_row(self, source_id, reason):
        """隔離原本と公開可能な固定エラーコードを分離する。"""
        if not isinstance(reason, str) or not re.fullmatch(
            r"[A-Z0-9_]{1,64}", reason
        ):
            raise BoundaryError("INVALID_QUARANTINE_REASON")
        return {**self.raw_row(source_id), "reason_code": reason}


def _payload(value):
    """Debezium JSON converter の payload wrapper を剥がす。"""
    if isinstance(value, dict) and "schema" in value and "payload" in value:
        return value["payload"], value["schema"]
    return value, None


def _typed(value, field):
    """Connect の型契約を確認し、未知の型を推測で受理しない。"""
    kind = field.get("type")
    if value is None:
        return field.get("optional", False) is True
    widths = {"int8": 8, "int16": 16, "int32": 32, "int64": 64}
    if kind in widths:
        bound = 1 << (widths[kind] - 1)
        return type(value) is int and -bound <= value < bound
    if kind in {"float", "float32", "float64", "double"}:
        return type(value) is int or isinstance(value, Decimal)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return type(value) is bool
    if kind == "bytes":
        if not isinstance(value, str):
            return False
        try:
            b64decode(value, validate=True)
        except (Base64Error, ValueError):
            return False
        return True
    if kind == "struct":
        return isinstance(value, dict) and _struct_matches(
            value, field.get("fields"), allow_unknown=True
        )
    if kind == "array":
        item = field.get("items")
        return (
            isinstance(value, list)
            and isinstance(item, dict)
            and all(_typed(element, item) for element in value)
        )
    if kind == "map":
        k, v = field.get("keys"), field.get("values")
        if not isinstance(k, dict) or not isinstance(v, dict):
            return False
        if isinstance(value, dict) and k.get("type") == "string":
            return all(_typed(element, v) for element in value.values())
        return isinstance(value, list) and all(
            isinstance(pair, list)
            and len(pair) == 2
            and _typed(pair[0], k)
            and _typed(pair[1], v)
            for pair in value
        )
    return False


def _struct_matches(value, fields, *, allow_unknown):
    """必須列の欠落と実値型の不一致を、定義済みの列に対して検査する。"""
    if not isinstance(fields, list):
        return False
    names = set()
    for field in fields:
        if not isinstance(field, dict) or not _identifier(field.get("field")):
            return False
        name = field["field"]
        if name in names:
            return False
        names.add(name)
        if name in value:
            if not _typed(value[name], field):
                return False
        elif field.get("optional") is not True and "default" not in field:
            return False
    return allow_unknown or names == set(value)


def _key(source, key):
    """主キー表の Kafka キーを設定と照合して正規化する。"""
    if not source.primary_key:
        if key is not None:
            raise BoundaryError("UNEXPECTED_KEY_CONTRACT")
        return None, None
    if key is None:
        raise BoundaryError("PRIMARY_KEY_CONTRACT_MISSING")
    payload, schema = _payload(_read_json(key))
    if not isinstance(payload, dict):
        raise Rejected("INVALID_PRIMARY_KEY")
    if set(payload) != set(source.primary_key):
        raise BoundaryError("PRIMARY_KEY_CONTRACT_CHANGED")
    if any(value is None for value in payload.values()):
        raise Rejected("INVALID_PRIMARY_KEY")
    if (
        not isinstance(schema, dict)
        or schema.get("type") != "struct"
        or not _struct_matches(
            payload, schema.get("fields"), allow_unknown=False
        )
    ):
        raise BoundaryError("PRIMARY_KEY_SCHEMA_UNVERIFIED")
    return canonical_json(payload), schema


def _lsn(value, required):
    """SQL Server LSN を比較可能な等幅形式へ正規化する。"""
    if value is None and not required:
        return None
    if not isinstance(value, str) or not _LSN.fullmatch(value.lower()):
        raise Rejected("INVALID_LSN")
    return value.lower()


def _integer_or_none(value, code):
    """長整数メタデータとして格納可能か検査する。"""
    if value is None or (type(value) is int and 0 <= value <= _MAX_I64):
        return value
    raise Rejected(code)


def _row_schemas(schema):
    """現在の列契約を before/after 型情報から作る。"""
    if not isinstance(schema, dict) or not isinstance(
        schema.get("fields"), list
    ):
        raise BoundaryError("ROW_SCHEMA_UNVERIFIED")
    candidates = {
        item.get("field"): item
        for item in schema["fields"]
        if isinstance(item, dict) and item.get("field") in {"before", "after"}
    }
    normalized = []
    for side in ("before", "after"):
        candidate = candidates.get(side)
        if not isinstance(candidate, dict) or not isinstance(
            candidate.get("fields"), list
        ):
            raise BoundaryError("ROW_SCHEMA_UNVERIFIED")
        fields = {}
        for field in candidate["fields"]:
            if (
                not isinstance(field, dict)
                or not _identifier(field.get("field"))
                or field["field"] in fields
                or not isinstance(field.get("type"), str)
                or type(field.get("optional", False)) is not bool
            ):
                raise BoundaryError("ROW_SCHEMA_UNVERIFIED")
            # schema 名・パラメーター込みで型変更を見落とさない。
            fields[field["field"]] = field
        normalized.append(fields)
    if normalized[0] != normalized[1]:
        raise BoundaryError("ROW_SCHEMA_UNVERIFIED")
    return normalized[0]


def field_contract(schema, pk_schema=None):
    """行の契約と Kafka キーの型から安定した検査用データを作る。"""
    if isinstance(pk_schema, dict):
        pk_schema = {
            key: value
            for key, value in pk_schema.items()
            if key not in {"name", "version", "doc"}
        }
    if isinstance(pk_schema, dict) and isinstance(
        pk_schema.get("fields"), list
    ):
        pk_schema["fields"] = sorted(
            pk_schema["fields"], key=lambda x: x["field"]
        )
    return canonical_json({"row": _row_schemas(schema), "key": pk_schema})


def check_evolution(previous, current):
    """既存列とキーの型を維持した nullable 列追加だけを許す。"""
    if previous is None or previous == current:
        return
    try:
        before = _read_json(previous.encode("ascii"))
        after = _read_json(current.encode("ascii"))
        old, new = before["row"], after["row"]
        if (
            before["key"] == after["key"]
            and all(new.get(key) == val for key, val in old.items())
            and all(
                value.get("optional") is True
                for key, value in new.items()
                if key not in old
            )
        ):
            return
    except (KeyError, AttributeError, TypeError, Rejected, UnicodeError):
        pass
    raise BoundaryError("SCHEMA_CHANGE_REQUIRES_APPROVAL")


def bronze_row(source, delivery):
    """業務表によらず Bronze 1行と、あれば列契約を返す。"""
    if source.topic != delivery.position.topic:
        raise BoundaryError("UNSELECTED_TOPIC")
    delivery.capture_proof(source)
    key, key_schema = _key(source, delivery.key)
    p = delivery.position
    row = {
        **p.columns(),
        "source_id": source.source_id,
        "source_logical_server": source.logical_server,
        "source_database": source.database,
        "source_schema": source.schema,
        "source_table": source.table,
        "primary_key_json": key,
        "operation": "tombstone",
        "before_json": None,
        "after_json": None,
        "commit_lsn": None,
        "change_lsn": None,
        "event_serial_no": None,
        "source_timestamp_ms": None,
        "transaction_id": None,
        "schema_version": None,
        "capture_generation": source.capture_generation,
        "ingested_at_ms": delivery.received_at_ms,
    }
    if delivery.value is None:
        return row, None
    event, schema = _payload(_read_json(delivery.value))
    if not isinstance(event, dict):
        raise Rejected("INVALID_ENVELOPE")
    op = event.get("op")
    if op not in ("r", "c", "u", "d"):
        raise Rejected("UNKNOWN_OPERATION")
    meta = event.get("source")
    if not isinstance(meta, dict):
        raise Rejected("SOURCE_MISSING")
    actual = tuple(meta.get(k) for k in ("name", "db", "schema", "table"))
    selected = (
        source.logical_server,
        source.database,
        source.schema,
        source.table,
    )
    if actual != selected:
        raise BoundaryError("SOURCE_CONTRACT_MISMATCH")

    before, after = event.get("before"), event.get("after")
    if not (
        (op in ("r", "c") and before is None and isinstance(after, dict))
        or (op == "u" and isinstance(before, dict) and isinstance(after, dict))
        or (op == "d" and isinstance(before, dict) and after is None)
    ):
        raise Rejected("INVALID_CHANGE_IMAGES")
    if source.primary_key:
        data = before if op == "d" else after
        if any(name not in data for name in source.primary_key) or (
            canonical_json({name: data[name] for name in source.primary_key})
            != key
        ):
            raise BoundaryError("PRIMARY_KEY_CONTRACT_MISMATCH")
        if op == "u" and (
            any(name not in before for name in source.primary_key)
            or canonical_json(
                {name: before[name] for name in source.primary_key}
            )
            != key
        ):
            raise BoundaryError("PRIMARY_KEY_UPDATE_REQUIRES_APPROVAL")
    row_fields = list(_row_schemas(schema).values())
    if any(
        image is not None
        and not _struct_matches(image, row_fields, allow_unknown=True)
        for image in (before, after)
    ):
        raise BoundaryError("ROW_SCHEMA_VALUE_MISMATCH")
    contract = field_contract(schema, key_schema)
    transaction = event.get("transaction")
    txid = transaction.get("id") if isinstance(transaction, dict) else None
    if txid is not None and not isinstance(txid, str):
        raise Rejected("INVALID_TRANSACTION")
    serial = meta.get("event_serial_no")
    if isinstance(serial, str) and re.fullmatch(r"[0-9]{1,19}", serial):
        serial = int(serial)
    row.update(
        operation=op,
        before_json=canonical_json(before) if before is not None else None,
        after_json=canonical_json(after) if after is not None else None,
        commit_lsn=_lsn(meta.get("commit_lsn"), required=op != "r"),
        change_lsn=_lsn(meta.get("change_lsn"), required=False),
        event_serial_no=_integer_or_none(serial, "INVALID_EVENT_SERIAL"),
        source_timestamp_ms=_integer_or_none(
            meta.get("ts_ms"), "INVALID_SOURCE_TIMESTAMP"
        ),
        transaction_id=txid,
        schema_version=hashlib.sha256(contract.encode("ascii")).hexdigest(),
    )
    return row, contract
