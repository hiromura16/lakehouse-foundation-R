"""新しい名前空間で CDC 履歴を追記し、Iceberg の確認証跡を返す。"""

import re
from dataclasses import dataclass

from infra.cdc.generic_contract import BoundaryError

_POSITION = (
    ("event_id", "string"),
    ("kafka_cluster_id", "string"),
    ("kafka_topic", "string"),
    ("kafka_topic_id", "string"),
    ("kafka_partition", "int32"),
    ("kafka_offset", "int64"),
    ("source_id", "string"),
)
RAW_COLUMNS = (
    *_POSITION,
    ("key_bytes", "binary"),
    ("value_bytes", "binary"),
    ("is_tombstone", "bool_"),
    ("received_at_ms", "int64"),
    ("capture_headers_json", "string"),
)
BRONZE_COLUMNS = (
    *_POSITION,
    ("source_logical_server", "string"),
    ("source_database", "string"),
    ("source_schema", "string"),
    ("source_table", "string"),
    ("primary_key_json", "string"),
    ("operation", "string"),
    ("before_json", "string"),
    ("after_json", "string"),
    ("commit_lsn", "string"),
    ("change_lsn", "string"),
    ("event_serial_no", "int64"),
    ("source_timestamp_ms", "int64"),
    ("transaction_id", "string"),
    ("schema_version", "string"),
    ("capture_generation", "string"),
    ("ingested_at_ms", "int64"),
)
QUARANTINE_COLUMNS = (*RAW_COLUMNS, ("reason_code", "string"))
_COLUMNS = {
    "raw": RAW_COLUMNS,
    "bronze": BRONZE_COLUMNS,
    "quarantine": QUARANTINE_COLUMNS,
}
_NAMES = {
    "raw": ("raw_cdc", "delivery_history"),
    "bronze": ("bronze_cdc", "change_events"),
    "quarantine": ("quarantine_cdc", "invalid_events"),
}
_OWNER = "foundation-r.generic-cdc.owner"
_RETRIES = "commit.retry.num-retries"
_TIMESTAMP = {"received_at_ms", "ingested_at_ms"}


@dataclass(frozen=True)
class Receipt:
    """Iceberg の実テーブルと main スナップショットを特定する。"""

    table_uuid: str
    snapshot_id: int | None


def arrow_schema(kind):
    """テーブル種別の固定 Arrow スキーマを返す。"""
    import pyarrow as pa

    return pa.schema(
        [
            (name, getattr(pa, data_type)())
            for name, data_type in _COLUMNS[kind]
        ]
    )


def _schema_matches(table, schema):
    """Arrow の通常型と large 型の保存上同じ対応を比較する。"""
    import pyarrow as pa

    def normalized(data_type):
        if pa.types.is_large_string(data_type):
            return pa.string()
        if pa.types.is_large_binary(data_type):
            return pa.binary()
        return data_type

    actual = table.schema().as_arrow()
    return actual.names == schema.names and [
        (normalized(field.type), field.nullable) for field in actual
    ] == [(normalized(field.type), field.nullable) for field in schema]


def _receipt(table):
    """現在の main スナップショットをテーブル実体と結びつける。"""
    value = table.current_snapshot()
    return Receipt(
        str(table.metadata.table_uuid),
        value.snapshot_id if value is not None else None,
    )


def verify_ancestry(table, saved):
    """消失・差替え・履歴分岐を許さず、現行表が証跡を含むか確認する。"""
    now = _receipt(table)
    if saved.table_uuid != now.table_uuid:
        raise BoundaryError("ICEBERG_TABLE_UUID_CHANGED")
    cursor = table.current_snapshot()
    visited = set()
    while cursor is not None and cursor.snapshot_id not in visited:
        if cursor.snapshot_id == saved.snapshot_id:
            return
        operation = getattr(
            getattr(cursor, "summary", None), "operation", None
        )
        if getattr(operation, "value", operation) != "append":
            raise BoundaryError("ICEBERG_NON_APPEND_DESCENDANT")
        visited.add(cursor.snapshot_id)
        if cursor.parent_snapshot_id is None:
            cursor = None
        else:
            cursor = table.snapshot_by_id(cursor.parent_snapshot_id)
            if cursor is None:
                raise BoundaryError("ICEBERG_SNAPSHOT_UNVERIFIED")
    if saved.snapshot_id is None and cursor is None:
        return
    raise BoundaryError("ICEBERG_SNAPSHOT_UNVERIFIED")


def _expected(kind, rows):
    """同じ ID に異なる内容を関連付けず、列が揃った行だけ扱う。"""
    out = {}
    fields = {name for name, _ in _COLUMNS[kind]}
    for row in rows:
        event_id = row.get("event_id")
        if (
            set(row) != fields
            or not isinstance(event_id, str)
            or not re.fullmatch("[a-f0-9]{64}", event_id)
            or event_id in out
        ):
            raise BoundaryError("INVALID_ICEBERG_BATCH")
        out[event_id] = row
    return out


def _select_snapshot(table, reference):
    """任意指定の証跡は現在の snapshot で代用しない。"""
    if reference is None:
        return table.current_snapshot()
    if str(table.metadata.table_uuid) != reference.table_uuid:
        raise BoundaryError("ICEBERG_TABLE_UUID_CHANGED")
    if reference.snapshot_id is None:
        return None
    snapshot = table.snapshot_by_id(reference.snapshot_id)
    if snapshot is None or snapshot.snapshot_id != reference.snapshot_id:
        raise BoundaryError("ICEBERG_PINNED_SNAPSHOT_UNAVAILABLE")
    return snapshot


def _ordered_windows(observed):
    """観測版の順序が曖昧なら、一部だけで判定しない。"""
    windows = sorted(
        (bounds[0], bounds[1], version) for version, bounds in observed.items()
    )
    if any(newer[0] <= old[1] for old, newer in zip(windows, windows[1:])):
        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
    return windows


def validate_schema_progress(observed, current, candidate, lsn):
    """現在版の遅延・新版の昇格とも他版の観測範囲を越えない。"""
    windows = _ordered_windows(observed)
    if lsn is None:
        if current is None and not windows:
            return
        if candidate != current or any(x[2] != current for x in windows):
            raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
        return
    if candidate != current and current is not None:
        if not windows or current not in observed:
            raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
        if any(
            version != candidate and high >= lsn
            for _, high, version in windows
        ):
            raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
    elif current is not None and windows and windows[-1][2] != current:
        # 未確定の後続版が見えている場合、現在版は既知範囲にだけ留める。
        _verify_schema_window(observed, current, windows[-1][2], lsn)
    elif any(
        version != candidate and high >= lsn for _, high, version in windows
    ):
        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
    lower, upper = observed.get(candidate, (lsn, lsn))
    update = min(lower, lsn), max(upper, lsn)
    proposed = {**observed, candidate: update}
    _ordered_windows(proposed)
    observed[candidate] = update


def _verify_schema_window(observed, prior, latest, lsn):
    """各版の観測区間が重ならず、旧版の範囲内である場合だけ許す。"""
    if prior == latest or prior not in observed or latest not in observed:
        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
    windows = _ordered_windows(observed)
    if windows[-1][2] != latest:
        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
    first, last = observed[prior]
    if not first <= lsn <= last:
        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")


def _seen(table, expected, reference=None, *, exact_clock=False):
    """固定した同じ snapshot でのみ重複を調べる。"""
    from pyiceberg.expressions import In

    snapshot = _select_snapshot(table, reference)
    if not expected or snapshot is None:
        return set()
    batches = table.scan(
        snapshot_id=snapshot.snapshot_id,
        row_filter=In("event_id", list(expected)),
    ).to_arrow_batch_reader()
    ids = set()
    for batch in batches:
        for record in batch.to_pylist():
            event_id = record.get("event_id")
            if event_id in ids or event_id not in expected:
                raise BoundaryError("ICEBERG_EVENT_NOT_UNIQUE")
            if any(
                record.get(key) != value
                for key, value in expected[event_id].items()
                if exact_clock or key not in _TIMESTAMP
            ):
                raise BoundaryError("ICEBERG_EVENT_CONTENT_MISMATCH")
            ids.add(event_id)
    return ids


class IcebergHistory:
    """照合した親が動いたら追記を拒否する、不変履歴の writer。"""

    def __init__(self, catalog, prefix):
        """既存の業務用名前空間とは分かれた固定境界を使う。"""
        if not isinstance(prefix, str) or not re.fullmatch(
            "[a-z][a-z0-9_]{0,43}", prefix
        ):
            raise BoundaryError("INVALID_ICEBERG_NAMESPACE")
        self._catalog = catalog
        self._prefix = prefix

    def identifier(self, kind):
        """この処理系が所有する完全修飾表名を返す。"""
        ns, table = _NAMES[kind]
        return f"{self._prefix}_{ns}", table

    def _load(self, kind, guard, *, create):
        """書込設定と完全なスキーマを照合し、異なる表を使わない。"""
        cat = self._catalog
        identifier = self.identifier(kind)
        namespace = (identifier[0],)
        schema = arrow_schema(kind)
        if create and not cat.namespace_exists(namespace):
            guard.assert_held()
            cat.create_namespace(namespace)
        if create and not cat.table_exists(identifier):
            guard.assert_held()
            cat.create_table(
                identifier,
                schema=schema,
                properties={
                    "format-version": "2",
                    _OWNER: self._prefix,
                    _RETRIES: "0",
                },
            )
        table = cat.load_table(identifier)
        if (
            table.properties.get(_OWNER) != self._prefix
            or table.properties.get(_RETRIES) != "0"
            or not _schema_matches(table, schema)
        ):
            raise BoundaryError("ICEBERG_SCHEMA_OR_OWNER_MISMATCH")
        return table

    def verify(self, kind, saved, guard):
        """再起動時に保存済みの UUID とスナップショットを確認する。"""
        guard.assert_held()
        verify_ancestry(self._load(kind, guard, create=False), saved)

    def assert_present(self, kind, rows, guard, *, reference=None):
        """末尾確定済み batch が Iceberg に残っていることを確認する。"""
        guard.assert_held()
        table = self._load(kind, guard, create=False)
        expected = _expected(kind, rows)
        if _seen(table, expected, reference) != set(expected):
            raise BoundaryError("ICEBERG_EVENTS_MISSING")
        return _receipt(table) if reference is None else reference

    def append(self, kind, rows, guard):
        """再読込と内容照合が成功した場合にだけ保存証跡を返す。

        PyIceberg 0.12 の main 親チェックを使い、retry による親の差替えは
        無効にする。同時作業や応答喪失下で、未確認の追加を繰り返さない。
        """
        import pyarrow as pa

        expected = _expected(kind, rows)
        guard.assert_held()
        table = self._load(kind, guard, create=True)
        parent = _receipt(table)
        existing = _seen(table, expected)
        remaining = [
            row for key, row in expected.items() if key not in existing
        ]
        append_failed = False
        if remaining:
            arrow = pa.Table.from_pylist(remaining, schema=arrow_schema(kind))
            # 照合と追記に同じ table を使い、途中で再取得しない。
            guard.assert_held()
            try:
                table.append(arrow, branch="main")
            except Exception:
                # 例外本文は出力せず、保存結果のみ再照合する。
                append_failed = True
        guard.assert_held()
        confirmed = self._load(kind, guard, create=False)
        verify_ancestry(confirmed, parent)
        if _seen(confirmed, expected) != set(expected):
            code = (
                "ICEBERG_COMMIT_NOT_CONFIRMED"
                if append_failed
                else "ICEBERG_EVENTS_MISSING"
            )
            raise BoundaryError(code)
        return _receipt(confirmed)

    def verify_lsn(self, broker, offset, last_lsn, guard, *, reference=None):
        """同じ Kafka 実体に属する確定済み Bronze の最大 LSN を検証する。"""
        from pyiceberg.expressions import And, EqualTo, LessThanOrEqual

        guard.assert_held()
        table = self._load("bronze", guard, create=False)
        snapshot = _select_snapshot(table, reference)
        newest = None
        if snapshot is not None:
            query = And(
                EqualTo("kafka_cluster_id", broker.cluster_id),
                EqualTo("kafka_topic_id", broker.topic_id),
                EqualTo("kafka_partition", broker.partition),
                LessThanOrEqual("kafka_offset", offset),
            )
            batches = table.scan(
                snapshot_id=snapshot.snapshot_id,
                row_filter=query,
                selected_fields=("commit_lsn",),
            ).to_arrow_batch_reader()
            for batch in batches:
                for lsn in batch.column(0).to_pylist():
                    if lsn is not None:
                        if not isinstance(lsn, str) or not re.fullmatch(
                            r"[0-9a-f]{8}:[0-9a-f]{8}:[0-9a-f]{4}", lsn
                        ):
                            raise BoundaryError("CHECKPOINT_LSN_UNVERIFIED")
                        newest = lsn if newest is None else max(newest, lsn)
        if newest != last_lsn:
            raise BoundaryError("CHECKPOINT_LSN_UNVERIFIED")

    def schema_windows(
        self, source_id, guard, *, baseline=None, receipt=None, resumed_rows=()
    ):
        """検証済みの再開バッチだけを除外し、他の全履歴を比較する。"""
        from pyiceberg.expressions import EqualTo

        guard.assert_held()
        if not self._catalog.table_exists(self.identifier("bronze")):
            if baseline is not None or receipt is not None:
                raise BoundaryError("BATCH_BRONZE_RECEIPT_UNVERIFIED")
            return {}
        table = self._load("bronze", guard, create=False)
        current = _receipt(table)
        if baseline is not None:
            verify_ancestry(table, baseline)
        elif resumed_rows or receipt is not None:
            verify_ancestry(table, Receipt(current.table_uuid, None))
        expected = _expected("bronze", resumed_rows)
        if receipt is not None:
            verify_ancestry(table, receipt)
            if _seen(table, expected, receipt, exact_clock=True) != set(
                expected
            ):
                raise BoundaryError("BATCH_BRONZE_RECEIPT_UNVERIFIED")
        # 後から追記された重複や別内容も現在版で拒否する。復旧処理の
        # 識別子が一致しても、全列が一致する行だけを観測区間から除く。
        excluded = _seen(table, expected, current, exact_clock=True)
        if receipt is not None and excluded != set(expected):
            raise BoundaryError("BATCH_BRONZE_RECEIPT_UNVERIFIED")
        if baseline is not None and excluded:
            # 元の確定履歴から同じ行を差し引かない。除外はその後の追記限定。
            if _seen(table, expected, baseline, exact_clock=True):
                raise BoundaryError("BATCH_BRONZE_OVERLAPS_CHECKPOINT")
        windows = {}
        if current.snapshot_id is not None:
            batches = table.scan(
                snapshot_id=current.snapshot_id,
                row_filter=EqualTo("source_id", source_id),
                selected_fields=("event_id", "schema_version", "commit_lsn"),
            ).to_arrow_batch_reader()
            for batch in batches:
                for row in batch.to_pylist():
                    if row["event_id"] in excluded:
                        continue
                    version, point = row["schema_version"], row["commit_lsn"]
                    if version is None or point is None:
                        continue
                    if not re.fullmatch(
                        r"[a-f0-9]{64}", version
                    ) or not re.fullmatch(
                        r"[0-9a-f]{8}:[0-9a-f]{8}:[0-9a-f]{4}", point
                    ):
                        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
                    low, high = windows.setdefault(version, (point, point))
                    windows[version] = min(low, point), max(high, point)
                    if len(windows) > 1024:
                        raise BoundaryError("CDC_SCHEMA_ORDER_UNVERIFIED")
        _ordered_windows(windows)
        return windows

    def replay_deliveries(
        self, topic_id, partition, first, last, guard, *, reference=None
    ):
        """指定された範囲だけを Raw から厳密に復元する。"""
        import base64
        import json

        from pyiceberg.expressions import (
            And,
            EqualTo,
            GreaterThanOrEqual,
            LessThanOrEqual,
        )

        from infra.cdc.generic_contract import (
            DELIVERY_OVERHEAD_BYTES,
            MAX_BATCH_BYTES,
            Delivery,
            Position,
        )

        if (
            type(first) is not int
            or type(last) is not int
            or not 0 <= first <= last
            or last - first >= 1000
        ):
            raise BoundaryError("INVALID_REPLAY_RANGE")
        guard.assert_held()
        table = self._load("raw", guard, create=False)
        snapshot = _select_snapshot(table, reference)
        if snapshot is None:
            raise BoundaryError("RAW_REPLAY_NOT_PROVEN")
        query = And(
            EqualTo("kafka_topic_id", topic_id),
            EqualTo("kafka_partition", partition),
            GreaterThanOrEqual("kafka_offset", first),
            LessThanOrEqual("kafka_offset", last),
        )
        reader = table.scan(
            snapshot_id=snapshot.snapshot_id, row_filter=query
        ).to_arrow_batch_reader()
        rows = []
        size = 0
        for arrow in reader:
            for row in arrow.to_pylist():
                size += (
                    len(row["key_bytes"] or b"")
                    + len(row["value_bytes"] or b"")
                    + len(row["capture_headers_json"])
                    + DELIVERY_OVERHEAD_BYTES
                )
                if size > MAX_BATCH_BYTES or len(rows) > last - first:
                    raise BoundaryError("RAW_REPLAY_BOUND_EXCEEDED")
                rows.append(row)
        rows.sort(key=lambda item: item["kafka_offset"])
        if [row["kafka_offset"] for row in rows] != list(
            range(first, last + 1)
        ):
            raise BoundaryError("RAW_REPLAY_NOT_PROVEN")
        result = []
        for row in rows:
            pos = Position(
                row["kafka_cluster_id"],
                row["kafka_topic_id"],
                row["kafka_topic"],
                partition,
                row["kafka_offset"],
            )
            if pos.event_id != row["event_id"] or (
                row["is_tombstone"] != (row["value_bytes"] is None)
            ):
                raise BoundaryError("RAW_REPLAY_NOT_PROVEN")
            try:
                encoded = json.loads(row["capture_headers_json"])
                if not isinstance(encoded, list):
                    raise TypeError
                capture = tuple(
                    base64.b64decode(item, validate=True)
                    if item is not None
                    else None
                    for item in encoded
                )
            except (ValueError, TypeError):
                raise BoundaryError("RAW_REPLAY_NOT_PROVEN") from None
            result.append(
                Delivery(
                    pos,
                    row["key_bytes"],
                    row["value_bytes"],
                    row["received_at_ms"],
                    capture,
                )
            )
        return tuple(result)
