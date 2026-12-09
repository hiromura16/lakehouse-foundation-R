"""nullable合成イベントが旧契約と同一LSNを使わないことを確認。"""

import json
import unittest

from kafka_fixture import add_optional, next_lsn

from infra.cdc.generic_contract import BoundaryError
from infra.cdc.generic_storage import validate_schema_progress


class NullableFixtureTest(unittest.TestCase):
    def test_successor_preserves_fixed_width_and_carries(self):
        self.assertEqual(
            next_lsn("00000001:FFFFFFFF:FFFF"), "00000002:00000000:0000"
        )
        for value in (None, "x:y:z", "ffffffff:ffffffff:ffff"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                next_lsn(value)

    def test_generated_nullable_has_strictly_later_schema_window(self):
        before = "00000022:00000123:0040"
        body = dict(
            schema={
                "fields": [
                    {"field": "before", "fields": []},
                    {"field": "after", "fields": []},
                ]
            },
            payload={
                "op": "u",
                "after": {"label": "anchor"},
                "source": {
                    "commit_lsn": before,
                    "change_lsn": "00000022:00000123:0030",
                },
            },
        )
        payload = json.loads(add_optional(json.dumps(body).encode()))[
            "payload"
        ]
        lsn = payload["source"]["commit_lsn"]
        self.assertGreater(lsn, before)
        self.assertLess(payload["source"]["change_lsn"], lsn)
        self.assertIsNone(payload["before"]["phase2_nullable_note"])
        self.assertEqual(payload["after"]["phase2_nullable_note"], "合成通知")
        observed = {"old": (before, before)}
        with self.assertRaisesRegex(BoundaryError, "CDC_SCHEMA_ORDER"):
            validate_schema_progress(observed, "old", "new", before)
        validate_schema_progress(observed, "old", "new", lsn)
        self.assertEqual(observed["new"], (lsn, lsn))
