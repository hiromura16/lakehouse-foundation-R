"""合成Kafkaを別groupの手動assignで読み、原本ハッシュのみを返す。"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from typing import Any

from confluent_kafka import Consumer, TopicPartition

_NAMES = (
    "fresh.alerts",
    "fresh.channels",
    "fresh.meters",
    "fresh.segments",
    "stage_area.___",
)


def digest(data: bytes | None) -> str | None:
    """NULLと空値を区別してSHA-256を返す。"""
    return None if data is None else hashlib.sha256(data).hexdigest()


def readback(prefix: str) -> list[list[Any]]:
    """隔離ブローカーの原本を最大1000件読み、group位置は更新しない。"""
    if re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None:
        raise ValueError("FIXTURE_PREFIX_REQUIRED")
    c = Consumer(
        {
            "bootstrap.servers": "generic-broker:9092",
            "group.id": prefix + "-independent-hash-readback",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "error",
        }
    )
    seen: list[list[Any]] = []
    try:
        for name in _NAMES:
            topic = f"{prefix}.cdc_generic_fixture.{name}"
            partition = TopicPartition(topic, 0)
            low, high = c.get_watermark_offsets(partition, timeout=10)
            if low != 0 or high < 1 or high > 1000:
                raise RuntimeError("FIXTURE_WATERMARK_UNVERIFIED")
            c.assign([TopicPartition(topic, 0, low)])
            for offset in range(low, high):
                msg = c.poll(10)
                if (
                    msg is None
                    or msg.error() is not None
                    or msg.topic() != topic
                    or msg.partition() != 0
                    or msg.offset() != offset
                ):
                    raise RuntimeError("FIXTURE_KAFKA_READBACK_GAP")
                seen.append(
                    [topic, 0, offset, digest(msg.key()), digest(msg.value())]
                )
            c.unassign()
            # 読取り中に追加された場合は明示的にやり直す。
            if c.get_watermark_offsets(partition, timeout=10) != (low, high):
                raise RuntimeError("FIXTURE_KAFKA_WATERMARK_MOVED")
    finally:
        c.close()
    return seen


if __name__ == "__main__":
    try:
        started = time.monotonic()
        result = readback(sys.argv[1])
        if time.monotonic() - started >= 120:
            raise RuntimeError("FIXTURE_KAFKA_READBACK_TIMEOUT")
        print(json.dumps(result, separators=(",", ":")))
    except (RuntimeError, ValueError):
        print("GENERIC_CDC_KAFKA_READBACK_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
