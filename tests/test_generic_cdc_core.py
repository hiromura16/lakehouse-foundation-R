"""CDC 汎用契約と、確定前後の障害を合成原本で検証する。"""

import base64
import json
import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from infra.cdc.generic_contract import (
    BoundaryError,
    Delivery,
    Position,
    Rejected,
    Source,
    bronze_row,
    check_evolution,
)
from infra.cdc.generic_kafka import BrokerPartition
from infra.cdc.generic_runtime import Ingestor, _event_rows
from infra.cdc.generic_storage import Receipt, _expected, verify_ancestry

CAPTURE = "capture-" + "a" * 64
SOURCE = Source(
    "dev", "data", "業務", "明細", ("id", "line"), True, "sample", CAPTURE
)
BROKER = BrokerPartition("cluster1", "topic1", "sample", 0, 0, 90, None)
FIELDS = [
    {"field": "id", "type": "int64", "optional": False},
    {"field": "line", "type": "int32", "optional": False},
]


def _typed_key(values):
    """実構成と同じ schema 有効の Connect key を組み立てる。"""
    known = {item["field"]: item for item in FIELDS}
    schema = {
        "type": "struct",
        "fields": [
            known.get(name, {"field": name, "type": "int64"})
            for name in values
        ],
    }
    return json.dumps({"schema": schema, "payload": values}).encode()


def _delivery(op="c", *, offset=0, fields=None, values=None, topic="sample"):
    """表名に依存しない Debezium JSON の合成配送を作る。"""
    fields = FIELDS if fields is None else fields
    data = {"id": 8, "line": 2} if values is None else values
    key = {"line": 2, "id": 8}
    pos = Position("cluster1", "topic1", topic, 0, offset)
    former = None
    latter = data
    if op == "d":
        former, latter = data, None
    if op == "u":
        former = {"id": 8, "line": 2}
    schema = {
        "fields": [
            {"field": side, "fields": fields, "type": "struct"}
            for side in ("before", "after")
        ]
    }
    envelope = {
        "schema": schema,
        "payload": {
            "source": {
                "name": "dev",
                "db": "data",
                "schema": "業務",
                "table": "明細",
                "commit_lsn": None if op == "r" else "00000000:00000000:000a",
                "change_lsn": "00000000:00000000:0009",
                "ts_ms": 100,
                "event_serial_no": "1",
            },
            "op": op,
            "before": former,
            "after": latter,
        },
    }
    value = None if op == "tombstone" else json.dumps(envelope).encode()
    return Delivery(pos, _typed_key(key), value, 1000, (CAPTURE.encode(),))


class TestContract(unittest.TestCase):
    """配送と業務列の境界を確認する。"""

    def test_event_id_contains_cluster_topic_and_full_position(self):
        p = _delivery().position
        self.assertEqual(p.event_id, replace(p).event_id)
        for field, value in (
            ("cluster_id", "cluster2"),
            ("topic_id", "topic2"),
            ("partition", 1),
            ("offset", 1),
        ):
            self.assertNotEqual(
                p.event_id, replace(p, **{field: value}).event_id
            )

    def test_unknown_topic_id_is_not_fabricated(self):
        with self.assertRaisesRegex(BoundaryError, "INVALID_KAFKA_POSITION"):
            Position("cluster1", "AAAAAAAAAAAAAAAAAAAAAA", "sample", 0, 0)

    def test_arbitrary_identifiers_do_not_use_a_business_mapping(self):
        s = Source(
            "west", "製造 DB", "schema.別", "table ]", (), False, "c", CAPTURE
        )
        self.assertEqual(len(s.source_id), 64)
        self.assertNotEqual(s.source_id, replace(s, schema="別").source_id)

    def test_selected_topic_only(self):
        with self.assertRaisesRegex(BoundaryError, "UNSELECTED_TOPIC"):
            bronze_row(SOURCE, _delivery(topic="other"))

    def test_key_canonicalization_on_different_order(self):
        ev = _delivery()
        row, _ = bronze_row(SOURCE, ev)
        again, _ = bronze_row(
            SOURCE, replace(ev, key=_typed_key({"id": 8, "line": 2}))
        )
        self.assertEqual(row["primary_key_json"], '{"id":8,"line":2}')
        self.assertEqual(row, again)

    def test_single_primary_key(self):
        s = replace(SOURCE, primary_key=("id",))
        row, _ = bronze_row(s, replace(_delivery(), key=_typed_key({"id": 8})))
        self.assertEqual(row["primary_key_json"], '{"id":8}')

    def test_keyless_source_cannot_have_current_state(self):
        with self.assertRaisesRegex(BoundaryError, "INVALID_PRIMARY_KEY"):
            replace(SOURCE, primary_key=())
        s = replace(SOURCE, primary_key=(), current_state=False)
        delivery = replace(_delivery(), key=None)
        row, _ = bronze_row(s, delivery)
        self.assertIsNone(row["primary_key_json"])

    def test_snapshot_insert_update_delete_and_tombstone(self):
        for op in ("r", "c", "u", "d", "tombstone"):
            with self.subTest(operation=op):
                row, schema = bronze_row(SOURCE, _delivery(op))
                self.assertEqual(row["operation"], op)
                self.assertEqual(
                    row["event_serial_no"], None if op == "tombstone" else 1
                )
                self.assertEqual(schema is None, op == "tombstone")
                self.assertEqual(
                    row["after_json"] is None, op in ("d", "tombstone")
                )

    def test_raw_empty_and_tombstone_are_distinct(self):
        ev = _delivery("tombstone")
        self.assertIsNone(ev.raw_row(SOURCE.source_id)["value_bytes"])
        empty = replace(ev, value=b"").raw_row(SOURCE.source_id)
        self.assertEqual(empty["value_bytes"], b"")
        self.assertFalse(empty["is_tombstone"])

    def test_poison_quarantined_with_original_binary(self):
        ev = replace(_delivery(), value=b"\xff")
        bronze, quarantine, *_ = _event_rows(SOURCE, [ev], None, None)
        self.assertFalse(bronze)
        self.assertEqual(quarantine[0]["value_bytes"], b"\xff")
        self.assertEqual(quarantine[0]["reason_code"], "INVALID_JSON")

    def test_duplicate_json_key_cannot_be_concealed(self):
        ev = replace(_delivery(), key=b'{"id":7,"id":8,"line":2}')
        with self.assertRaisesRegex(Rejected, "INVALID_JSON"):
            bronze_row(SOURCE, ev)

    def test_unsupported_operation_quarantined(self):
        with self.assertRaisesRegex(Rejected, "UNKNOWN_OPERATION"):
            bronze_row(SOURCE, _delivery("q"))

    def test_schema_required(self):
        ev = _delivery()
        payload = json.loads(ev.value)["payload"]
        with self.assertRaisesRegex(BoundaryError, "ROW_SCHEMA_UNVERIFIED"):
            bronze_row(SOURCE, replace(ev, value=json.dumps(payload).encode()))

    def test_nullable_addition_allowed_and_schema_hashed(self):
        row, original = bronze_row(SOURCE, _delivery())
        added = [
            *FIELDS,
            {"field": "多言語", "type": "string", "optional": True},
        ]
        new_row, updated = bronze_row(
            SOURCE,
            _delivery(
                fields=added, values={"id": 8, "line": 2, "多言語": "例"}
            ),
        )
        check_evolution(original, updated)
        self.assertNotEqual(row["schema_version"], new_row["schema_version"])

    def test_required_addition_removal_and_type_change_blocked(self):
        _, original = bronze_row(SOURCE, _delivery())
        for fields in (
            FIELDS[:1],
            [dict(FIELDS[0], type="string"), FIELDS[1]],
            [*FIELDS, {"field": "new", "type": "string", "optional": False}],
        ):
            change = json.loads(original)
            change["row"] = {item["field"]: item for item in fields}
            changed = json.dumps(
                change, ensure_ascii=True, separators=(",", ":")
            )
            with self.assertRaisesRegex(BoundaryError, "SCHEMA_CHANGE"):
                check_evolution(original, changed)

    def test_decimal_text_is_not_rounded_by_float(self):
        ev = _delivery()
        body = ev.value.replace(
            b'"after": {"id": 8, "line": 2}',
            b'"after": {"id": 8, "line": 2, "x": '
            b"123456789.123456789123456789}",
        )
        row, _ = bronze_row(SOURCE, replace(ev, value=body))
        self.assertIn("123456789.123456789123456789", row["after_json"])

    def test_primary_key_change_needs_approval(self):
        ev = _delivery("u")
        with self.assertRaisesRegex(BoundaryError, "PRIMARY_KEY_CONTRACT"):
            bronze_row(SOURCE, replace(ev, key=b'{"different":8,"line":2}'))

    def test_lsn_regression_stops(self):
        ev = _delivery()
        with self.assertRaisesRegex(BoundaryError, "CDC_LSN_REGRESSION"):
            _event_rows(SOURCE, [ev], None, "00000000:00000001:0000")

    def test_invalid_structural_source_is_not_quarantined_and_committed(self):
        ev = _delivery()
        with self.assertRaisesRegex(BoundaryError, "SOURCE_CONTRACT_MISMATCH"):
            bronze_row(replace(SOURCE, table="別"), ev)


class _Lock:
    """制御DBの writer lock を合成する。"""

    def assert_held(self):
        """テスト内では一つの writer だけが所有する。"""


class _Control:
    """段階遷移とチェックポイントの順序を記録する。"""

    def __init__(self, trace):
        self.trace = trace
        self.state = SimpleNamespace(
            status="active", schema_fingerprint=None, schema_contract=None
        )
        self.cp = SimpleNamespace(
            offset=-1,
            cluster_id="cluster1",
            topic_id="topic1",
            generation=0,
            schema_fingerprint=None,
            schema_contract=None,
            last_lsn=None,
            raw=None,
            bronze=None,
        )
        self.active = None
        self.retryable = None
        self.reject_checkpoint = False
        self.reject_raw_transition = False

    @contextmanager
    def writer_lock(self):
        yield _Lock()

    def register_source(self, source):
        self.state.source = source
        return source

    def record_identity_conflict(self, *_args):
        self.trace.append("KAFKA_TOPIC_ID_CHANGED")

    def claim_generation(self, *_args):
        self.cp.generation += 1
        if self.active is not None:
            self.active.generation = self.cp.generation
        return self.cp

    def load_checkpoint(self, *_args):
        return self.cp

    def load_source(self, _source):
        return self.state if hasattr(self.state, "source") else None

    def load_pending(self, *_args):
        return self.active

    def begin_batch(self, _source, _partition, _generation, first, last):
        self.trace.append("polled")
        self.active = SimpleNamespace(
            batch_id=1,
            generation=self.cp.generation,
            first_offset=first,
            last_offset=last,
            phase="polled",
            raw=None,
            bronze=None,
        )
        return self.active

    def advance_batch(self, _batch, _generation, old, next_stage, proof=None):
        if next_stage == "raw_committed" and self.reject_raw_transition:
            raise OSError("dummy")
        if self.active.phase != old:
            raise AssertionError("invalid test phase")
        self.active.phase = next_stage
        self.trace.append(next_stage)
        if next_stage == "raw_committed":
            self.active.raw = proof
        elif next_stage == "bronze_committed":
            self.active.bronze = proof
        elif next_stage == "kafka_committed":
            self.active = None

    def checkpoint_batch(self, _batch, _generation, proof, **kwargs):
        if self.reject_checkpoint:
            raise OSError("dummy")
        self.trace.append("checkpointed")
        self.active.phase = "checkpointed"
        self.cp.offset = self.active.last_offset
        self.cp.last_lsn, self.cp.raw, self.cp.bronze = proof
        self.schema_update = kwargs.get("schema_update")
        if self.schema_update is not None:
            _, self.state.schema_fingerprint, self.state.schema_contract = (
                self.schema_update
            )
        update = kwargs.get("partition_schema_update")
        if update is not None:
            _, self.cp.schema_fingerprint, self.cp.schema_contract = update

    def block_source(self, _source, _partition, _generation, code):
        if self.state.status != "active":
            raise BoundaryError("CONTROL_SOURCE_NOT_ACTIVE")
        self.state.status = "blocked"
        self.trace.append(code)

    def record_failure(self, _batch, _generation, phase, code, retryable):
        self.retryable = (phase, code, retryable)
        if not retryable:
            self.state.status = "blocked"

    def begin_replay(self, *_args, pending_batch_id=None):
        self.trace.append(("replay_begin", pending_batch_id))

    def finish_replay(self, *_args, reason_code=None):
        self.trace.append(("replay_finish", reason_code))


class _Storage:
    """保存結果・確認済み原本・応答喪失を模擬する。"""

    def __init__(self, trace):
        self.trace = trace
        self.error = None
        self.data = {}
        self.history = {}
        self.windows = {}
        self.lose_bronze_receipt = False
        self.window_calls = []
        self.raw_references = []

    def append(self, kind, rows, _guard):
        self.trace.append(kind)
        if kind == self.error:
            raise BoundaryError("ICEBERG_COMMIT_NOT_CONFIRMED")
        self.data[kind] = rows
        saved = self.history.setdefault(kind, {})
        for row in rows:
            saved.setdefault(row["event_id"], row)
        if kind == "bronze" and self.lose_bronze_receipt:
            raise BoundaryError("ICEBERG_COMMIT_NOT_CONFIRMED")
        return Receipt(kind, 9)

    def verify(self, _kind, _saved, _guard):
        return None

    def assert_present(self, kind, rows, _guard, *, reference=None):
        if kind == "raw":
            self.raw_references.append(("verify", reference))
        if any(
            self.history.get(kind, {}).get(row["event_id"], {}).get(key)
            != value
            for row in rows
            for key, value in row.items()
            if key not in ("received_at_ms", "ingested_at_ms")
        ):
            raise BoundaryError("ICEBERG_EVENTS_MISSING")

    def replay_deliveries(
        self, _topic_id, _part, _first, _last, _guard, *, reference=None
    ):
        self.raw_references.append(("read", reference))
        rows = self.history.get("raw", {}).values()
        selected = sorted(
            (
                r
                for r in rows
                if r["kafka_topic_id"] == _topic_id
                and r["kafka_partition"] == _part
                and _first <= r["kafka_offset"] <= _last
            ),
            key=lambda r: r["kafka_offset"],
        )
        return tuple(
            Delivery(
                Position(
                    r["kafka_cluster_id"],
                    _topic_id,
                    r["kafka_topic"],
                    _part,
                    r["kafka_offset"],
                ),
                r["key_bytes"],
                r["value_bytes"],
                r["received_at_ms"],
                tuple(
                    base64.b64decode(h) if h is not None else None
                    for h in json.loads(r["capture_headers_json"])
                ),
            )
            for r in selected
        )

    def schema_windows(
        self, _source, _guard, *, baseline=None, receipt=None, resumed_rows=()
    ):
        stored = self.history.get("bronze", {})
        exact = {
            row["event_id"]
            for row in resumed_rows
            if stored.get(row["event_id"]) == row
        }
        self.window_calls.append((baseline, receipt, len(exact)))
        result = dict(self.windows)
        for key, row in stored.items():
            if key in exact or row["commit_lsn"] is None:
                continue
            version, lsn = row["schema_version"], row["commit_lsn"]
            lo, hi = result.get(version, (lsn, lsn))
            result[version] = (min(lo, lsn), max(hi, lsn))
        return result

    def verify_lsn(self, _broker, _offset, lsn, _guard):
        if lsn != "00000000:00000000:000a":
            raise BoundaryError("CHECKPOINT_LSN_UNVERIFIED")


class _Kafka:
    """同期コミットの成功・失敗・応答消失を区別する。"""

    def __init__(self, trace):
        self.trace = trace
        self.observed = BROKER
        self.fail = False
        self.lost = False

    def assert_same_partition(self, _broker):
        return self.observed

    def commit(self, _broker, offset, *, prior):
        self.trace.append("kafka")
        if not self.fail:
            self.observed = replace(self.observed, committed=offset)
        if self.fail or self.lost:
            raise BoundaryError("KAFKA_COMMIT_NOT_CONFIRMED")


class TestRuntime(unittest.TestCase):
    """途中失敗時にオフセットを前進させない。"""

    def setUp(self):
        self.trace = []
        self.ctrl = _Control(self.trace)
        self.storage = _Storage(self.trace)
        self.kafka = _Kafka(self.trace)
        self.worker = Ingestor((SOURCE,), self.ctrl, self.storage, self.kafka)
        for name, fn in (
            (
                "_source",
                lambda s, b: SimpleNamespace(
                    cluster_id=b.cluster_id,
                    topic_id=b.topic_id,
                    capture_generation=s.capture_generation,
                ),
            ),
            ("_phase", lambda n: n),
            ("_proof", lambda p: p),
            ("_checkpoint_proof", lambda *p: p),
        ):
            p = patch("infra.cdc.generic_runtime." + name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(self.worker.assign(BROKER), 0)

    def test_checkpoint_then_sync_commit(self):
        self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(
            self.trace,
            [
                "polled",
                "raw",
                "raw_committed",
                "bronze",
                "bronze_committed",
                "checkpointed",
                "kafka",
                "kafka_committed",
            ],
        )
        self.assertEqual(self.ctrl.schema_update[0], None)
        self.assertEqual(self.kafka.observed.committed, 1)

    def test_raw_and_bronze_failure_do_not_commit(self):
        self.storage.error = "raw"
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertNotIn("kafka", self.trace)
        self.storage.error = "bronze"
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertNotIn("kafka", self.trace)
        self.assertEqual(self.ctrl.cp.offset, -1)
        self.assertEqual(self.trace.count("raw"), 2)

    def test_checkpoint_failure_does_not_commit(self):
        self.ctrl.reject_checkpoint = True
        with self.assertRaisesRegex(
            BoundaryError, "CDC_DEPENDENCY_UNAVAILABLE"
        ):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertNotIn("kafka", self.trace)
        self.assertEqual(self.ctrl.active.phase, "bronze_committed")

    def test_acknowledgement_loss_confirms_without_reappend(self):
        self.kafka.lost = True
        with self.assertRaisesRegex(BoundaryError, "KAFKA_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(self.ctrl.active.phase, "checkpointed")
        self.assertEqual(self.worker.assign(self.kafka.observed), 1)
        self.assertIsNone(self.ctrl.active)
        self.assertEqual(self.trace.count("raw"), 1)
        self.assertEqual(self.trace.count("kafka"), 1)

    def test_behind_broker_recovers_only_the_proven_pending_batch(self):
        self.kafka.fail = True
        with self.assertRaisesRegex(BoundaryError, "KAFKA_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(self.worker.assign(BROKER), 1)
        self.kafka.fail = False
        self.worker.after_assign()
        self.assertEqual(self.kafka.observed.committed, 1)
        self.assertEqual(self.trace.count("raw"), 1)

    def test_checkpointed_recovery_uses_only_checkpointed_raw_snapshot(self):
        self.kafka.fail = True
        with self.assertRaisesRegex(BoundaryError, "KAFKA_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(self.worker.assign(BROKER), 1)
        self.assertEqual(
            self.storage.raw_references,
            [("verify", self.ctrl.cp.raw), ("read", self.ctrl.cp.raw)]
            + [("read", self.ctrl.cp.raw), ("verify", self.ctrl.cp.raw)] * 2,
        )

    def test_unknown_terminal_replay_is_not_reported_as_success(self):
        self.kafka.fail = True
        with self.assertRaisesRegex(BoundaryError, "KAFKA_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(self.worker.assign(BROKER), 1)
        self.kafka.fail = False
        with (
            patch.object(self.ctrl, "finish_replay", side_effect=OSError),
            self.assertRaisesRegex(
                BoundaryError, "REPLAY_TERMINAL_UNVERIFIED"
            ),
        ):
            self.worker.after_assign()
        self.assertEqual(self.kafka.observed.committed, 1)
        self.assertNotIn(("replay_finish", None), self.trace)

    def test_gap_never_advances_kafka(self):
        with self.assertRaisesRegex(BoundaryError, "KAFKA_DELIVERY_GAP"):
            self.worker.ingest(("sample", 0), (_delivery(offset=1),))
        self.assertNotIn("kafka", self.trace)

    def test_retention_gap_requires_operator(self):
        with self.assertRaisesRegex(BoundaryError, "KAFKA_RETENTION"):
            self.worker.assign(replace(BROKER, low=5))

    def test_topic_recreated_requires_operator(self):
        with self.assertRaisesRegex(BoundaryError, "KAFKA_TOPIC_ID_CHANGED"):
            self.worker.assign(replace(BROKER, topic_id="replacement"))

    def test_poison_is_durable_before_checkpoint(self):
        ev = replace(_delivery(), value=b"\xff")
        self.worker.ingest(("sample", 0), (ev,))
        self.assertLess(
            self.trace.index("quarantine"), self.trace.index("checkpointed")
        )
        self.assertEqual(self.storage.data["bronze"], [])
        self.assertEqual(self.kafka.observed.committed, 1)

    def test_typed_key_is_required_when_current_state_has_key(self):
        event = replace(_delivery(), key=b'{"id":8,"line":2}')
        with self.assertRaisesRegex(
            BoundaryError, "PRIMARY_KEY_SCHEMA_UNVERIFIED"
        ):
            self.worker.ingest(("sample", 0), (event,))
        self.assertIn("raw", self.trace)
        self.assertIn("quarantine", self.trace)
        self.assertNotIn("kafka", self.trace)
        self.assertEqual(self.storage.data["raw"][0]["key_bytes"], event.key)
        self.assertEqual(
            self.storage.data["quarantine"][0]["reason_code"],
            "PRIMARY_KEY_SCHEMA_UNVERIFIED",
        )

    def test_known_wrong_row_type_stays_raw_and_quarantined(self):
        event = _delivery(
            fields=[*FIELDS, {"field": "count", "type": "int64"}],
            values={"id": 8, "line": 2, "count": "not-an-int"},
        )
        with self.assertRaisesRegex(
            BoundaryError, "ROW_SCHEMA_VALUE_MISMATCH"
        ):
            self.worker.ingest(("sample", 0), (event,))
        self.assertIn("raw", self.trace)
        self.assertIn("quarantine", self.trace)
        self.assertNotIn("checkpointed", self.trace)

    def test_clean_offset_cannot_hide_corrupted_checkpoint_lsn(self):
        self.worker.ingest(("sample", 0), (_delivery(),))
        self.ctrl.cp.last_lsn = "00000000:00000000:000e"
        with self.assertRaisesRegex(
            BoundaryError, "CHECKPOINT_LSN_UNVERIFIED"
        ):
            self.worker.assign(self.kafka.observed)

    def test_raw_committed_bronze_failure_replays_from_raw_on_restart(self):
        self.storage.error = "bronze"
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(self.ctrl.active.phase, "raw_committed")
        self.storage.error = None
        self.assertEqual(self.worker.assign(self.kafka.observed), 1)
        self.worker.after_assign()
        self.assertEqual(self.kafka.observed.committed, 1)
        self.assertEqual(self.trace.count("raw"), 1)

    def test_capture_marker_change_is_quarantined_without_commit(self):
        event = replace(_delivery(), capture_headers=(b"unexpected",))
        with self.assertRaisesRegex(
            BoundaryError, "CAPTURE_GENERATION_CHANGED"
        ):
            self.worker.ingest(("sample", 0), (event,))
        self.assertEqual(
            self.storage.data["quarantine"][0]["reason_code"],
            "CAPTURE_GENERATION_CHANGED",
        )
        self.assertNotIn("kafka", self.trace)

    def test_missing_and_duplicate_capture_marks_do_not_pass_contract(self):
        marker = CAPTURE.encode()
        for records, code in (
            ((), "CAPTURE_ATTESTATION_MISSING"),
            ((marker, marker), "CAPTURE_ATTESTATION_AMBIGUOUS"),
        ):
            with self.assertRaisesRegex(BoundaryError, code):
                bronze_row(
                    SOURCE, replace(_delivery(), capture_headers=records)
                )

    def test_recovery_journal_does_not_complete_before_downstream(self):
        self.storage.error = "bronze"
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertEqual(self.worker.assign(self.kafka.observed), 1)
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.after_assign()
        self.assertIn(("replay_begin", 1), self.trace)
        self.assertIn(
            ("replay_finish", "ICEBERG_COMMIT_NOT_CONFIRMED"), self.trace
        )
        self.assertNotIn(("replay_finish", None), self.trace)
        self.assertIsNone(self.kafka.observed.committed)

    def test_nonretryable_record_does_not_block_twice_or_replace_error(self):
        event = replace(_delivery(), capture_headers=())
        with self.assertRaisesRegex(
            BoundaryError, "CAPTURE_ATTESTATION_MISSING"
        ):
            self.worker.ingest(("sample", 0), (event,))
        self.assertEqual(self.ctrl.state.status, "blocked")
        self.assertEqual(
            self.ctrl.retryable,
            ("raw_committed", "CAPTURE_ATTESTATION_MISSING", False),
        )
        self.assertNotIn("CAPTURE_ATTESTATION_MISSING", self.trace)

    def _three_schema_versions(self):
        """一つの Kafka 区画で複数の nullable 列追加を配送する。"""
        records = []
        for i in range(3):
            optional = [
                {"field": f"extra{j}", "type": "string", "optional": True}
                for j in range(i)
            ]
            event = _delivery(offset=i, fields=[*FIELDS, *optional])
            body = json.loads(event.value)
            body["payload"]["source"]["commit_lsn"] = (
                f"00000000:00000000:{10 + i:04x}"
            )
            records.append(replace(event, value=json.dumps(body).encode()))
        return tuple(records)

    def test_unreceipted_bronze_resumes_multiple_promotions(self):
        events = self._three_schema_versions()
        self.storage.lose_bronze_receipt = True
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.ingest(("sample", 0), events)
        self.assertEqual(self.ctrl.active.phase, "raw_committed")
        self.assertEqual(len(self.storage.history["bronze"]), 3)
        self.assertIsNone(self.kafka.observed.committed)
        self.storage.lose_bronze_receipt = False
        self.assertEqual(self.worker.assign(BROKER), 3)
        self.worker.after_assign()
        self.assertEqual(self.kafka.observed.committed, 3)
        self.assertEqual(len(self.storage.history["bronze"]), 3)
        self.assertEqual(self.storage.window_calls[-1], (None, None, 3))

    def test_receipted_bronze_resumes_after_failed_checkpoint(self):
        events = self._three_schema_versions()
        self.ctrl.reject_checkpoint = True
        with self.assertRaisesRegex(
            BoundaryError, "CDC_DEPENDENCY_UNAVAILABLE"
        ):
            self.worker.ingest(("sample", 0), events)
        self.assertEqual(self.ctrl.active.phase, "bronze_committed")
        saved_bronze = self.ctrl.active.bronze
        self.assertIsNone(self.kafka.observed.committed)
        self.ctrl.reject_checkpoint = False
        self.assertEqual(self.worker.assign(BROKER), 3)
        self.worker.after_assign()
        self.assertEqual(self.kafka.observed.committed, 3)
        self.assertEqual(len(self.storage.history["bronze"]), 3)
        self.assertEqual(
            self.storage.window_calls[-1], (None, saved_bronze, 3)
        )

    def test_raw_clock_survives_two_independent_interruptions(self):
        events = self._three_schema_versions()
        redelivered = tuple(
            replace(event, received_at_ms=event.received_at_ms + 1000)
            for event in events
        )
        self.ctrl.reject_raw_transition = True
        with self.assertRaisesRegex(
            BoundaryError, "CDC_DEPENDENCY_UNAVAILABLE"
        ):
            self.worker.ingest(("sample", 0), events)
        self.assertEqual(self.ctrl.active.phase, "polled")
        self.assertIsNone(self.kafka.observed.committed)
        self.ctrl.reject_raw_transition = False
        self.assertEqual(self.worker.assign(BROKER), 0)
        self.storage.lose_bronze_receipt = True
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_COMMIT"):
            self.worker.ingest(("sample", 0), redelivered)
        self.assertEqual(self.ctrl.active.phase, "raw_committed")
        self.assertIsNone(self.kafka.observed.committed)
        self.assertEqual(
            [
                r["ingested_at_ms"]
                for r in self.storage.history["bronze"].values()
            ],
            [event.received_at_ms for event in events],
        )
        self.storage.lose_bronze_receipt = False
        self.assertEqual(self.worker.assign(BROKER), 3)
        self.worker.after_assign()
        self.assertEqual(self.kafka.observed.committed, 3)
        self.assertEqual(len(self.storage.history["raw"]), 3)
        self.assertEqual(len(self.storage.history["bronze"]), 3)

    def _poison_reason(self, event):
        with self.assertRaises(Rejected) as result:
            bronze_row(SOURCE, event)
        return str(result.exception)

    def test_schema_boundary_quarantines_only_offender_and_actual_poison(self):
        valid, offending, third = self._three_schema_versions()
        poison = replace(third, value=b"not-json")
        version = bronze_row(SOURCE, valid)[0]["schema_version"]
        self.storage.windows[version] = (
            "00000000:00000000:000a",
            "00000000:00000000:0014",
        )
        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            self.worker.ingest(("sample", 0), (valid, offending, poison))
        quarantined = self.storage.history["quarantine"]
        self.assertEqual(len(self.storage.history["raw"]), 3)
        self.assertNotIn(valid.position.event_id, quarantined)
        self.assertEqual(
            quarantined[poison.position.event_id]["reason_code"],
            self._poison_reason(poison),
        )
        self.assertTrue(
            quarantined[offending.position.event_id]["reason_code"].startswith(
                "CDC_SCHEMA_ORDER"
            )
        )
        self.assertNotEqual(
            quarantined[poison.position.event_id]["reason_code"],
            quarantined[offending.position.event_id]["reason_code"],
        )
        self.assertIsNone(self.kafka.observed.committed)
        self.assertEqual(self.ctrl.cp.offset, -1)
        self.assertNotIn("bronze", self.storage.history)

    def test_old_consumer_generation_cannot_write(self):
        self.ctrl.cp.generation += 1
        with self.assertRaisesRegex(BoundaryError, "STALE_CHECKPOINT"):
            self.worker.ingest(("sample", 0), (_delivery(),))
        self.assertNotIn("raw", self.trace)


class TestRuntimeBuffer(unittest.TestCase):
    """複数パーティションに分かれた未確定原本の総量を制限する。"""

    def test_count_limit_does_not_delay_byte_limit(self):
        from infra.cdc.generic_contract import delivery_size
        from infra.cdc.generic_runtime import run

        first = _delivery()
        second = replace(first, position=replace(first.position, partition=1))
        events = iter([first, second, None])
        flushed = []

        def poll(_timeout):
            try:
                return next(events)
            except StopIteration:
                raise KeyboardInterrupt from None

        broker = SimpleNamespace(
            subscribe=lambda *_: None, poll=poll, close=lambda: None
        )
        fake = SimpleNamespace(
            after_assign=lambda: None,
            pending_length=lambda _: None,
            ingest=lambda key, records: flushed.append((key, tuple(records))),
        )
        with (
            patch("infra.cdc.generic_runtime.KafkaDeliveries") as kafka,
            patch("infra.cdc.generic_runtime.Ingestor") as ingestor,
            patch(
                "infra.cdc.generic_runtime.MAX_BATCH_BYTES",
                delivery_size(first) + 100,
            ),
        ):
            kafka.return_value = broker
            ingestor.return_value = fake
            run(
                sources=(SOURCE,),
                kafka_settings={},
                group_id="test",
                poll_seconds=1,
                batch_size=1000,
                catalog=None,
                control=None,
                namespace="test",
            )
        self.assertEqual(
            flushed, [(("sample", 0), (first,)), (("sample", 1), (second,))]
        )


class TestSchemaWindows(unittest.TestCase):
    """同じソースの複数版について、途中の版を飛ばさない。"""

    def test_three_versions_reject_old_version_after_intermediate_change(self):
        from infra.cdc.generic_storage import _verify_schema_window

        observed = {"v1": (10, 17), "v2": (20, 26), "v3": (30, 34)}
        _verify_schema_window(observed, "v1", "v3", 15)
        _verify_schema_window(observed, "v2", "v3", 25)
        for version, lsn in (("v1", 25), ("v2", 27), ("unknown", 12)):
            with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
                _verify_schema_window(observed, version, "v3", lsn)

    def test_promotion_cannot_go_back_before_other_partition(self):
        from infra.cdc.generic_storage import validate_schema_progress

        windows = {"v1": (10, 30)}
        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            validate_schema_progress(windows, "v1", "v2", 20)
        self.assertEqual(windows, {"v1": (10, 30)})

    def test_same_batch_promotions_and_same_schema_require_order(self):
        from infra.cdc.generic_storage import validate_schema_progress

        windows = {"v1": (10, 15)}
        validate_schema_progress(windows, "v1", "v2", 20)
        validate_schema_progress(windows, "v2", "v2", 30)
        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            validate_schema_progress(windows, "v2", "v3", 25)
        validate_schema_progress(windows, "v2", "v3", 32)
        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            validate_schema_progress(windows, "v3", "v3", 28)
        self.assertEqual(
            windows, {"v1": (10, 15), "v2": (20, 30), "v3": (32, 32)}
        )

    def test_overlap_or_unproven_latest_is_not_a_schema_interval(self):
        from infra.cdc.generic_storage import _verify_schema_window

        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            _verify_schema_window(
                {"v1": (10, 21), "v2": (20, 25)}, "v1", "v2", 12
            )
        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            _verify_schema_window({"v1": (10, 15)}, "v1", "v2", 12)


class TestStorageProof(unittest.TestCase):
    """スナップショット証跡と重複原本の拒否を確かめる。"""

    def _table(self, table_uuid, ancestry):
        snapshots = {
            x: SimpleNamespace(
                snapshot_id=x,
                parent_snapshot_id=parent,
                summary=SimpleNamespace(operation="append"),
            )
            for x, parent in ancestry.items()
        }
        return SimpleNamespace(
            metadata=SimpleNamespace(table_uuid=table_uuid),
            current_snapshot=lambda: next(iter(snapshots.values()), None),
            snapshot_by_id=snapshots.get,
        )

    def test_safety_proof_requires_same_table_uuid_and_ancestor(self):
        t = self._table("one", {12: 8, 8: None})
        verify_ancestry(t, Receipt("one", 8))
        with self.assertRaisesRegex(BoundaryError, "UUID_CHANGED"):
            verify_ancestry(t, Receipt("two", 8))
        with self.assertRaisesRegex(BoundaryError, "SNAPSHOT_UNVERIFIED"):
            verify_ancestry(t, Receipt("one", 7))

    def test_delete_descendant_is_not_an_append_only_proof(self):
        table = self._table("one", {12: 8, 8: None})
        table.current_snapshot().summary.operation = "delete"
        with self.assertRaisesRegex(BoundaryError, "ICEBERG_NON_APPEND"):
            verify_ancestry(table, Receipt("one", 8))

    def test_duplicate_event_within_write_batch_is_not_silently_ignored(self):
        row = _delivery().raw_row(SOURCE.source_id)
        with self.assertRaisesRegex(BoundaryError, "INVALID_ICEBERG_BATCH"):
            _expected("raw", (row, dict(row)))


if __name__ == "__main__":
    unittest.main()
