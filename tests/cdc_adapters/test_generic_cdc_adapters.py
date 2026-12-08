"""実 PyArrow／Kafka 型と格納時の親チェックを合成環境で確認する。"""

import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from infra.cdc.generic_contract import BoundaryError, Delivery, Position
from infra.cdc.generic_storage import IcebergHistory


class _Guard:
    """書込み直前のロック再照合を確認するためのテスト用ガード。"""

    def assert_held(self):
        """このテスト内で所有者は変わらない。"""


class TestIcebergWriter(unittest.TestCase):
    """アダプターの公開メソッドから競合と応答喪失を検証する。"""

    def setUp(self):
        from infra.cdc.generic_storage import arrow_schema

        self.snapshot = SimpleNamespace(snapshot_id=1, parent_snapshot_id=None)
        self.next_snapshot = self.snapshot
        self.scanned = []
        self.current_rows = []
        self.snapshot_rows = {}
        self.events = []
        self.schema = arrow_schema("raw")
        self.error_mode = None
        self.table = SimpleNamespace(
            properties={
                "foundation-r.generic-cdc.owner": "synthetic",
                "commit.retry.num-retries": "0",
            },
            metadata=SimpleNamespace(table_uuid="one"),
            current_snapshot=lambda: self.next_snapshot,
            schema=lambda: SimpleNamespace(as_arrow=lambda: self.schema),
            snapshot_by_id=lambda sid: self.snapshot if sid == 1 else None,
            scan=self._scan,
            append=self._append,
        )
        self.catalog = SimpleNamespace(
            namespace_exists=lambda _: True,
            table_exists=lambda _: True,
            load_table=lambda _: self.table,
        )
        self.writer = IcebergHistory(self.catalog, "synthetic")
        item = Delivery(
            Position("cluster", "topic", "name", 0, 0), b"x", b"y", 1
        )
        self.row = item.raw_row("example")

    def _scan(self, *, snapshot_id, row_filter, selected_fields=None):
        """実 Arrow の結果を返す簡易 snapshot scan。"""
        import pyarrow as pa
        from pyiceberg.expressions import And, EqualTo, In

        self.assertIsInstance(row_filter, (And, EqualTo, In))
        self.scanned.append(snapshot_id)
        rows = self.snapshot_rows.get(snapshot_id, self.current_rows)
        if isinstance(row_filter, EqualTo):
            rows = [
                row
                for row in rows
                if row[row_filter.term.name] == row_filter.literal.value
            ]
        elif isinstance(row_filter, In):
            values = {item.value for item in row_filter.literals}
            rows = [row for row in rows if row[row_filter.term.name] in values]
        table = pa.Table.from_pylist(rows, schema=self.schema)
        if selected_fields is not None:
            table = table.select(selected_fields)
        return SimpleNamespace(to_arrow_batch_reader=table.to_reader)

    def _append(self, arrow, *, branch):
        """擬似的な commit、競合および応答喪失を再現する。"""
        self.events.append(("append", branch))
        if self.error_mode == "conflict":
            raise RuntimeError("private text should not be copied")
        self.current_rows.extend(arrow.to_pylist())
        from pyiceberg.table.snapshots import Operation

        self.next_snapshot = SimpleNamespace(
            snapshot_id=2,
            parent_snapshot_id=1,
            summary=SimpleNamespace(operation=Operation.APPEND),
        )
        if self.error_mode == "lost":
            raise RuntimeError("private text should not be copied")

    def test_exact_bytes_are_present_after_a_verified_append(self):
        receipt = self.writer.append("raw", [self.row], _Guard())
        self.assertEqual((receipt.table_uuid, receipt.snapshot_id), ("one", 2))
        self.assertEqual(self.scanned, [1, 2])
        self.assertEqual(self.events, [("append", "main")])
        self.assertEqual(self.current_rows[0]["value_bytes"], b"y")

    def test_lost_response_confirms_same_content_without_reappend(self):
        self.error_mode = "lost"
        receipt = self.writer.append("raw", [self.row], _Guard())
        self.assertEqual(receipt.snapshot_id, 2)
        self.writer.append(
            "raw", [dict(self.row, received_at_ms=999)], _Guard()
        )
        self.assertEqual(len(self.events), 1)

    def test_conflict_does_not_retry_a_blind_append(self):
        self.error_mode = "conflict"
        with self.assertRaisesRegex(
            BoundaryError, "ICEBERG_COMMIT_NOT_CONFIRMED"
        ):
            self.writer.append("raw", [self.row], _Guard())
        self.assertEqual(self.events, [("append", "main")])

    def test_changed_payload_at_existing_id_stops(self):
        self.current_rows = [dict(self.row, value_bytes=b"changed")]
        with self.assertRaisesRegex(BoundaryError, "EVENT_CONTENT_MISMATCH"):
            self.writer.append("raw", [self.row], _Guard())
        self.assertFalse(self.events)

    def test_multiple_existing_rows_at_an_id_stop(self):
        self.current_rows = [self.row, dict(self.row)]
        with self.assertRaisesRegex(BoundaryError, "EVENT_NOT_UNIQUE"):
            self.writer.append("raw", [self.row], _Guard())
        self.assertFalse(self.events)

    def test_replay_reads_authorized_snapshot_not_current_delta(self):
        from infra.cdc.generic_storage import Receipt

        self.snapshot_rows[1] = [self.row]
        self.current_rows = [dict(self.row, value_bytes=b"other")]
        self.next_snapshot = SimpleNamespace(
            snapshot_id=2, parent_snapshot_id=1
        )
        reference = Receipt("one", 1)
        items = self.writer.replay_deliveries(
            "topic", 0, 0, 0, _Guard(), reference=reference
        )
        self.assertEqual(items[0].value, b"y")
        self.writer.assert_present(
            "raw", [self.row], _Guard(), reference=reference
        )
        self.assertEqual(self.scanned, [1, 1])
        with self.assertRaisesRegex(
            BoundaryError, "PINNED_SNAPSHOT_UNAVAILABLE"
        ):
            self.writer.replay_deliveries(
                "topic", 0, 0, 0, _Guard(), reference=Receipt("one", 3)
            )
        with self.assertRaisesRegex(
            BoundaryError, "ICEBERG_TABLE_UUID_CHANGED"
        ):
            self.writer.replay_deliveries(
                "topic", 0, 0, 0, _Guard(), reference=Receipt("other", 1)
            )

    def _bronze_history(self):
        """版変更前後の複数の実 Arrow スナップショットを構成する。"""
        from infra.cdc.generic_storage import arrow_schema

        self.schema = arrow_schema("bronze")
        common = {name: None for name in self.schema.names} | {
            "source_id": "test-source",
            "kafka_cluster_id": "cluster",
            "kafka_topic_id": "topic",
            "kafka_topic": "name",
            "kafka_partition": 0,
            "operation": "c",
            "ingested_at_ms": 1000,
        }
        rows = [
            common
            | {
                "event_id": mark * 64,
                "schema_version": mark * 64,
                "kafka_offset": idx,
                "commit_lsn": f"00000000:00000000:{lsn:04x}",
            }
            for idx, mark, lsn in ((0, "a", 10), (1, "b", 20), (2, "c", 30))
        ]
        operation = SimpleNamespace(operation="append")
        self.snapshot = SimpleNamespace(
            snapshot_id=1, parent_snapshot_id=None, summary=operation
        )
        mid = SimpleNamespace(
            snapshot_id=2, parent_snapshot_id=1, summary=operation
        )
        self.next_snapshot = SimpleNamespace(
            snapshot_id=3, parent_snapshot_id=2, summary=operation
        )
        self.table.snapshot_by_id = {
            1: self.snapshot,
            2: mid,
            3: self.next_snapshot,
        }.get
        contrary = rows[0] | {
            "event_id": "d" * 64,
            "kafka_offset": 3,
            "commit_lsn": "00000000:00000000:0013",
        }
        self.snapshot_rows = {1: rows[:1], 2: rows, 3: [*rows, contrary]}
        return rows

    def test_schema_excludes_only_same_rows_and_keeps_later_old_observations(
        self,
    ):
        from infra.cdc.generic_storage import Receipt

        rows = self._bronze_history()
        for receipt in (None, Receipt("one", 2)):
            windows = self.writer.schema_windows(
                "test-source",
                _Guard(),
                baseline=Receipt("one", 1),
                receipt=receipt,
                resumed_rows=rows[1:],
            )
            self.assertEqual(
                windows,
                {
                    "a" * 64: (
                        "00000000:00000000:000a",
                        "00000000:00000000:0013",
                    )
                },
            )

    def test_schema_does_not_exclude_changed_clock_or_baseline_row(self):
        from infra.cdc.generic_storage import Receipt

        rows = self._bronze_history()
        with self.assertRaisesRegex(BoundaryError, "EVENT_CONTENT_MISMATCH"):
            self.writer.schema_windows(
                "test-source",
                _Guard(),
                baseline=Receipt("one", 1),
                resumed_rows=[dict(rows[1], ingested_at_ms=1001)],
            )
        with self.assertRaisesRegex(BoundaryError, "OVERLAPS_CHECKPOINT"):
            self.writer.schema_windows(
                "test-source",
                _Guard(),
                baseline=Receipt("one", 1),
                receipt=Receipt("one", 2),
                resumed_rows=rows,
            )

    def test_retry_property_disables_parent_replacement(self):
        self.table.properties["commit.retry.num-retries"] = "4"
        with self.assertRaisesRegex(BoundaryError, "SCHEMA_OR_OWNER_MISMATCH"):
            self.writer.append("raw", [self.row], _Guard())
        self.assertFalse(self.events)


class TestBrokerTypes(unittest.TestCase):
    """ピン留めされた Kafka クライアントの実際の型を注入する。"""

    def setUp(self):
        from confluent_kafka import TopicPartition, Uuid

        from infra.cdc.generic_kafka import KafkaDeliveries

        self.TopicPartition = TopicPartition
        self.topic_id = Uuid(100, 200)
        self.canary = SimpleNamespace(
            name="events",
            topic_id=self.topic_id,
            partitions=[SimpleNamespace(id=0)],
        )
        self.answer = SimpleNamespace(result=lambda **_: self.canary)
        self.admin = SimpleNamespace(
            list_topics=lambda **_: SimpleNamespace(cluster_id="cluster1"),
            describe_topics=lambda *_args, **_: {"events": self.answer},
        )
        self.rows = [TopicPartition("events", 0)]
        self.commits = []
        self.consumer = SimpleNamespace(
            get_watermark_offsets=lambda *_args, **_: (0, 10),
            committed=lambda *_args, **_: self.rows,
            commit=self._commit,
        )
        with (
            patch("confluent_kafka.Consumer", return_value=self.consumer) as c,
            patch(
                "confluent_kafka.admin.AdminClient", return_value=self.admin
            ),
        ):
            self.adapter = KafkaDeliveries({}, "cdc-test-group")
            cfg = c.call_args.args[0]
        self.assertIs(cfg["enable.auto.commit"], False)
        self.assertEqual(cfg["log_level"], 0)
        self.assertTrue(cfg["logger"].disabled)
        self.assertEqual(cfg["auto.offset.reset"], "error")

    def _commit(self, *, offsets, asynchronous):
        self.commits.append((offsets, asynchronous))
        return offsets

    def test_metadata_and_sync_commit_use_canonical_broker_types(self):
        observed = self.adapter.describe("events", 0)
        self.assertEqual(observed.topic_id, str(self.topic_id))
        self.assertIsNone(observed.committed)
        self.adapter._assigned[("events", 0)] = observed
        self.adapter.commit(observed, 5, prior=None)
        requested, asynchronous = self.commits[0]
        self.assertFalse(asynchronous)
        self.assertEqual(requested[0].offset, 5)

    def test_signed_topic_id_uses_kafka_url_safe_base64(self):
        from confluent_kafka import Uuid

        native = Uuid(-288511851128422400, 2)
        self.assertEqual(str(native), "+/8AAAAAAAAAAAAAAAAAAg")
        self.canary.topic_id = native
        first = self.adapter.describe("events", 0)
        second = self.adapter.describe("events", 0)
        self.assertEqual(first.topic_id, "-_8AAAAAAAAAAAAAAAAAAg")
        self.assertEqual(first, second)

    def test_zero_absent_and_malformed_topic_ids_fail_closed(self):
        from confluent_kafka import Uuid

        invalid_ids = (Uuid(0, 0), None, "A" * 22, "-_8AAAAAAAAAAAAAAAAAAg")
        self.assertTrue(bool(invalid_ids[0]))
        for candidate in invalid_ids:
            with self.subTest(candidate=type(candidate)):
                self.canary.topic_id = candidate
                with self.assertRaisesRegex(
                    BoundaryError, "^TOPIC_ID_UNVERIFIED$"
                ):
                    self.adapter.describe("events", 0)
        del self.canary.topic_id
        with self.assertRaisesRegex(BoundaryError, "^TOPIC_ID_UNVERIFIED$"):
            self.adapter.describe("events", 0)

    def test_topic_identity_change_stops_before_commit(self):
        observed = self.adapter.describe("events", 0)
        self.adapter._assigned[("events", 0)] = observed
        with self.assertRaisesRegex(BoundaryError, "KAFKA_TOPIC_ID_CHANGED"):
            self.adapter.commit(
                replace(observed, topic_id="different"), 4, prior=None
            )
        self.assertFalse(self.commits)

    def test_broker_confirmed_offset_cannot_be_rewound(self):
        observed = self.adapter.describe("events", 0)
        self.adapter._assigned[("events", 0)] = observed
        self.rows[0] = self.TopicPartition("events", 0, 7)
        with self.assertRaisesRegex(
            BoundaryError, "KAFKA_COMMIT_POSITION_UNSAFE"
        ):
            self.adapter.commit(observed, 4, prior=None)
        self.assertFalse(self.commits)


if __name__ == "__main__":
    unittest.main()
