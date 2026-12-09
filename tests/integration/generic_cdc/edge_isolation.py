"""Edge送信の停止と再開時にも、別の実CDCが進むことを待ち合わせる。"""

from __future__ import annotations

import io
import json
import os
import time
from hashlib import sha256
from pathlib import Path

from hosted_stage import from_hosted

from native.edge import outbox


def wait_for_marker(path: Path, timeout: int = 210) -> None:
    """別の検査が成功した印だけを待つ。外部には接続しない。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file() and path.read_text() == "confirmed\n":
            return
        time.sleep(1)
    raise RuntimeError("FIXTURE_EDGE_CDC_EVIDENCE_TIMEOUT")


class Destination:
    """合成バイトの宛先。停止・保留中に実ネットワークへ送らない。"""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.available = False
        self.objects: dict[str, bytes] = {}
        self.paused = False

    def put_object(
        self, *, Bucket, Key, Body, IfNoneMatch, Metadata, ContentType
    ) -> None:
        """再送の先頭を待ち、並行中のCDC受入を確認してから保存。"""
        if (
            Bucket != outbox.DESTINATION
            or IfNoneMatch != "*"
            or not isinstance(Body, bytes)
            or Metadata != {"sha256": sha256(Body).hexdigest()}
            or ContentType != outbox.r2.MIME_TYPES[Path(Key).suffix]
        ):
            raise RuntimeError("FIXTURE_EDGE_DESTINATION_CONTRACT")
        if not self.available:
            raise OSError("FIXTURE_EDGE_DESTINATION_OFFLINE")
        if Key in self.objects:
            raise RuntimeError("FIXTURE_EDGE_OBJECT_DUPLICATE")
        if not self.paused:
            self.paused = True
            (self.base / "edge-replay.ready").write_text("confirmed\n")
            wait_for_marker(self.base / "edge-replay.cdc")
        self.objects[Key] = Body

    def get_object(self, *, Bucket, Key):
        """受信側のバイト照合をOutboxに返す。"""
        if Bucket != outbox.DESTINATION or Key not in self.objects:
            raise RuntimeError("FIXTURE_EDGE_UNKNOWN_OBJECT")
        return {"Body": io.BytesIO(self.objects[Key])}


def main() -> int:
    """実Outboxが保留・再送中だけCDCを2度進める合成試験。"""
    stage = from_hosted(os.environ).root
    data = stage / "edge-fixture"
    data.mkdir(mode=0o700)
    body = b"key,value\nfixture,1\n"
    artifact = data / "summary.csv"
    artifact.write_bytes(body)
    manifest = data / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "format_version": 1,
                "classification": "approved_external",
                "dataset": "factory_daily_production",
                "release": "1",
                "files": [
                    {
                        "name": artifact.name,
                        "size_bytes": len(body),
                        "sha256": sha256(body).hexdigest(),
                    }
                ],
            }
        )
    )
    limits = outbox.Limits(
        pending=2, bytes=8192, records=3, attempts=2, delay=5, max_delay=5
    )
    now = 100
    queue_path = data / "queue.sqlite"
    queue = outbox.Outbox(queue_path, limits, clock=lambda: now)
    dest = Destination(stage)
    if not queue.enqueue(manifest) or queue.deliver_one(dest) != "pending":
        raise RuntimeError("FIXTURE_EDGE_NOT_RETAINED")
    if queue.summary()["retained"] != 1 or dest.objects:
        raise RuntimeError("FIXTURE_EDGE_OFFLINE_WROTE_OBJECTS")
    (stage / "edge-offline.ready").write_text("confirmed\n")
    wait_for_marker(stage / "edge-offline.cdc")
    now = 110
    queue = outbox.Outbox(queue_path, limits, clock=lambda: now)
    dest.available = True
    if queue.deliver_one(dest) != "acked" or queue.summary()["retained"]:
        raise RuntimeError("FIXTURE_EDGE_REPLAY_NOT_ACKED")
    if sorted(dest.objects.values()) != sorted([body, manifest.read_bytes()]):
        raise RuntimeError("FIXTURE_EDGE_REPLAY_BYTES_MISMATCH")
    print("GENERIC_CDC_EDGE_OUTBOX_ISOLATION_PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
