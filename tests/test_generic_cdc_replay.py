"""明示された範囲以外に影響しない監査用再構築の回帰。"""

import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from test_generic_cdc_core import SOURCE, _delivery

from infra.cdc.generic_contract import BoundaryError
from infra.cdc.generic_replay import ReplayRequest, replay_history
from infra.cdc.generic_storage import Receipt


class TestOperatorReplay(unittest.TestCase):
    """Kafka に接続せず、現用履歴は読取りだけにする。"""

    def setUp(self):
        self.raw_uuid = "00000000-0000-4000-8000-000000000001"
        self.cp = SimpleNamespace(
            raw=Receipt(self.raw_uuid, 9),
            generation=7,
            offset=0,
            cluster_id="cluster1",
            topic_id="topic1",
        )
        self.events = []
        self.delivery = (_delivery(),)
        self.target_rows = {}
        scope = (
            SOURCE.source_id,
            "cluster1",
            "topic1",
            0,
            0,
            0,
            self.raw_uuid,
            9,
        )
        self.request = ReplayRequest(
            "a" * 64,
            *scope[:6],
            7,
            *scope[6:],
            ReplayRequest.namespace_for(*scope),
        )
        self.control = SimpleNamespace(
            writer_lock=self._lock,
            load_checkpoint=lambda *_: self.cp,
            load_source=lambda *_: SimpleNamespace(source=SOURCE),
            begin_replay=lambda *_: self.events.append(("begin",)),
            finish_replay=lambda *_, **kw: self.events.append(
                ("finish", kw.get("reason_code"))
            ),
        )

    @contextmanager
    def _lock(self):
        yield SimpleNamespace(assert_held=lambda: None)

    def _history(self, _catalog, namespace):
        if namespace == "live":
            return SimpleNamespace(
                verify=lambda *args: self.events.append(("verify", args[0])),
                replay_deliveries=lambda *_, **kw: self._pinned(kw),
                assert_present=lambda *args, **kw: self.events.append(
                    ("assert", args[0], kw["reference"])
                ),
            )

        self.assertEqual(namespace, self.request.destination_namespace)

        def append(kind, rows, _guard):
            self.events.append(("append", kind))
            for row in rows:
                self.target_rows.setdefault(row["event_id"], row)
            return Receipt("audit", 3)

        return SimpleNamespace(append=append)

    def _pinned(self, kwargs):
        self.events.append(("read", kwargs["reference"]))
        return self.delivery

    def _run(self, request=None, live="live"):
        with patch("infra.cdc.generic_replay.IcebergHistory", self._history):
            return replay_history(
                source=SOURCE,
                request=request or self.request,
                control=self.control,
                catalog=None,
                live_namespace=live,
            )

    def test_exact_scope_replay_isolated_and_duplicate_safe(self):
        made = self._run()
        repeated = self._run(replace(self.request, replay_id="b" * 64))
        self.assertEqual(made.bronze_count, 1)
        self.assertEqual(made.bronze, repeated.bronze)
        self.assertTrue(made.includes_offset_zero)
        self.assertEqual(
            made.checkpoint_candidate_lsn, "00000000:00000000:000a"
        )
        self.assertEqual(len(self.target_rows), 1)
        self.assertEqual(self.cp.offset, 0)
        self.assertEqual(self.cp.generation, 7)
        self.assertEqual(
            self.events,
            [
                ("verify", "raw"),
                ("begin",),
                ("read", self.cp.raw),
                ("assert", "raw", self.cp.raw),
                ("append", "bronze"),
                ("finish", None),
            ]
            * 2,
        )

    def test_mismatched_durable_generation_scope_does_not_write(self):
        with self.assertRaisesRegex(BoundaryError, "REPLAY_SOURCE_SCOPE"):
            self._run(replace(self.request, checkpoint_generation=8))
        self.assertFalse(self.events)

    def test_same_live_and_replay_namespace_rejected(self):
        with self.assertRaisesRegex(BoundaryError, "REPLAY_DESTINATION"):
            self._run(live=self.request.destination_namespace)
        self.assertFalse(self.events)

    def test_destination_is_derived_from_exact_range_and_identity(self):
        with self.assertRaisesRegex(BoundaryError, "REPLAY_DESTINATION"):
            replace(self.request, last_offset=1)
        self.assertFalse(self.events)

    def test_missing_raw_range_marks_failure_without_advance(self):
        self.delivery = ()
        with self.assertRaises(BoundaryError):
            self._run()
        self.assertEqual(self.cp.offset, 0)
        self.assertEqual(self.events[-1], ("finish", "INVALID_BATCH_SIZE"))
        self.assertFalse(self.target_rows)


if __name__ == "__main__":
    unittest.main()
