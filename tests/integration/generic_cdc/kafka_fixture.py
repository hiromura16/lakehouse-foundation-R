"""合成Kafkaだけに nullable 進化と poison を追加する。"""

from __future__ import annotations

import copy
import json
import re
import sys
from typing import Any

from confluent_kafka import Consumer, Producer, TopicPartition

FIXTURE_EXTENSION = "phase2_nullable_note"


def add_optional(msg: bytes) -> bytes:
    """既存の合成 UPDATE を複製し、optional列だけを追加する。"""
    if len(msg) > 1024 * 1024:
        raise ValueError("FIXTURE_ENVELOPE_TOO_LARGE")
    envelope: dict[str, Any] = json.loads(msg)
    if set(envelope) != {"schema", "payload"}:
        raise ValueError("FIXTURE_SCHEMAFUL_REQUIRED")
    payload = envelope["payload"]
    if payload["op"] != "u" or not isinstance(payload["after"], dict):
        raise ValueError("FIXTURE_UPDATE_REQUIRED")
    fields = envelope["schema"]["fields"]
    body_fields = {
        row["field"]: row
        for row in fields
        if row["field"] in {"before", "after"}
    }
    if set(body_fields) != {"before", "after"}:
        raise ValueError("FIXTURE_BEFORE_AFTER_SCHEMA_REQUIRED")
    for shape in body_fields.values():
        if any(col["field"] == FIXTURE_EXTENSION for col in shape["fields"]):
            raise ValueError("FIXTURE_NULLABLE_ALREADY_PRESENT")
        shape["fields"].append(
            {"field": FIXTURE_EXTENSION, "type": "string", "optional": True}
        )
    payload["before"] = copy.deepcopy(payload["after"])
    payload["before"][FIXTURE_EXTENSION] = None
    payload["after"][FIXTURE_EXTENSION] = "合成通知"
    return json.dumps(
        envelope, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def source_event(
    topic: str, prefix: str
) -> tuple[bytes, bytes, list[tuple[str, bytes]]]:
    """別groupで既存の新規合成UPDATEだけを選び、元のgroupを変更しない。"""
    c = Consumer(
        {
            "bootstrap.servers": "generic-broker:9092",
            "group.id": prefix + "-envelope-copy-fixture",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "error",
        }
    )
    try:
        low, high = c.get_watermark_offsets(
            TopicPartition(topic, 0), timeout=5
        )
        if low != 0 or not 1 <= high <= 100:
            raise ValueError("FIXTURE_KAFKA_POSITION_INVALID")
        c.assign([TopicPartition(topic, 0, low)])
        for expected in range(low, high):
            msg = c.poll(10)
            if msg is None or msg.error() or msg.offset() != expected:
                raise ValueError("FIXTURE_KAFKA_READBACK_GAP")
            value = msg.value()
            key = msg.key()
            if (
                key is not None
                and value is not None
                and json.loads(value)["payload"]["op"] == "u"
            ):
                headers = list(msg.headers() or ())
                marker = [
                    h
                    for h, v in headers
                    if h == "x-foundation-cdc-generation" and v is not None
                ]
                if len(marker) != 1:
                    raise ValueError("FIXTURE_CAPTURE_MARKER_MISSING")
                return key, value, headers
        raise ValueError("FIXTURE_UPDATE_NOT_FOUND")
    finally:
        c.close()


def send(prefix: str) -> tuple[int, int]:
    """合成producerの配達確認を待って、2件のoffsetを返す。"""
    if re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None:
        raise ValueError("FIXTURE_PREFIX_REQUIRED")
    topic = f"{prefix}.cdc_generic_fixture.fresh.meters"
    key, source, headers = source_event(topic, prefix)
    p = Producer(
        {
            "bootstrap.servers": "generic-broker:9092",
            "enable.idempotence": True,
            "acks": "all",
            "message.timeout.ms": 10000,
        }
    )
    offsets = []
    failures = []

    def delivered(error, msg) -> None:
        if error is not None or msg.partition() != 0 or msg.topic() != topic:
            failures.append(1)
        else:
            offsets.append(msg.offset())

    for body in (add_optional(source), b'{"malformed_fixture":'):
        p.produce(
            topic, value=body, key=key, partition=0, on_delivery=delivered
        )
    if p.flush(15) or failures or len(offsets) != 2:
        raise ValueError("FIXTURE_DELIVERY_UNCONFIRMED")
    if offsets[1] != offsets[0] + 1:
        raise ValueError("FIXTURE_OFFSET_SEQUENCE_UNCONFIRMED")
    return tuple(offsets)


if __name__ == "__main__":
    try:
        changed, poison = send(sys.argv[1])
        print(json.dumps({"changed": changed, "poison": poison}))
    except (ValueError, RuntimeError, KeyError, TypeError):
        print("GENERIC_CDC_KAFKA_INJECTION_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
