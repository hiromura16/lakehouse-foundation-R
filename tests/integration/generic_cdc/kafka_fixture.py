"""合成Kafkaだけに nullable 進化と poison を追加する。"""

from __future__ import annotations

import copy
import json
import re
import sys
from typing import Any

FIXTURE_EXTENSION = "phase2_nullable_note"


def next_lsn(value: object) -> str:
    """合成配送だけに、正規化固定幅の厳密な後続LSNを生成する。"""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-fA-F]{8}:[0-9a-fA-F]{8}:[0-9a-fA-F]{4}", value
    ):
        raise ValueError("FIXTURE_ANCHOR_LSN_INVALID")
    next_position = int(value.replace(":", ""), 16) + 1
    if next_position >= 1 << 80:
        raise ValueError("FIXTURE_ANCHOR_LSN_OVERFLOW")
    encoded = f"{next_position:020x}"
    return f"{encoded[:8]}:{encoded[8:16]}:{encoded[16:]}"


def add_optional(msg: bytes) -> bytes:
    """実UPDATEと別のLSNで、合成配送にoptional列を加える。"""
    if len(msg) > 1024 * 1024:
        raise ValueError("FIXTURE_ENVELOPE_TOO_LARGE")
    envelope: dict[str, Any] = json.loads(msg)
    if set(envelope) != {"schema", "payload"}:
        raise ValueError("FIXTURE_SCHEMAFUL_REQUIRED")
    payload = envelope["payload"]
    if payload["op"] != "u" or not isinstance(payload["after"], dict):
        raise ValueError("FIXTURE_UPDATE_REQUIRED")
    source = payload["source"]
    commit = next_lsn(source.get("commit_lsn"))
    change = next_lsn(source.get("change_lsn"))
    if change > commit:
        raise ValueError("FIXTURE_ANCHOR_LSN_ORDER_INVALID")
    source["commit_lsn"] = commit
    source["change_lsn"] = change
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


def eligible_body(value: bytes) -> dict[str, Any] | None:
    """読み返し時に同じfixtureが投入したpoisonを候補にしない。"""
    try:
        parsed = json.loads(value)
    except (UnicodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def source_event(
    topic: str, prefix: str, operation: str = "u"
) -> tuple[bytes, bytes, list[tuple[str, bytes]]]:
    """別groupで既存の新規合成UPDATEだけを選び、元のgroupを変更しない。"""
    from confluent_kafka import Consumer, TopicPartition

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
        chosen = None
        for expected in range(low, high):
            msg = c.poll(10)
            if msg is None or msg.error() or msg.offset() != expected:
                raise ValueError("FIXTURE_KAFKA_READBACK_GAP")
            value = msg.value()
            key = msg.key()
            if (
                key is not None
                and value is not None
                and (parsed := eligible_body(value)) is not None
                and parsed["payload"]["op"] == operation
            ):
                headers = list(msg.headers() or ())
                marker = [
                    h
                    for h, v in headers
                    if h == "x-foundation-cdc-generation" and v is not None
                ]
                if len(marker) != 1:
                    raise ValueError("FIXTURE_CAPTURE_MARKER_MISSING")
                chosen = key, value, headers
        if chosen is not None:
            return chosen
        raise ValueError("FIXTURE_UPDATE_NOT_FOUND")
    finally:
        c.close()


def send(prefix: str) -> tuple[int, int]:
    """合成producerの配達確認を待って、2件のoffsetを返す。"""
    from confluent_kafka import Producer

    if re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None:
        raise ValueError("FIXTURE_PREFIX_REQUIRED")
    topic = f"{prefix}.cdc_generic_fixture.fresh.channels"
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
            topic,
            value=body,
            key=key,
            headers=headers,
            partition=0,
            on_delivery=delivered,
        )
    if p.flush(15) or failures or len(offsets) != 2:
        raise ValueError("FIXTURE_DELIVERY_UNCONFIRMED")
    if offsets[1] != offsets[0] + 1:
        raise ValueError("FIXTURE_OFFSET_SEQUENCE_UNCONFIRMED")
    return tuple(offsets)


def send_bad_marker(prefix: str, shape: str) -> int:
    """異常なマーカーは既に作った合成topicにだけ追加する。"""
    from confluent_kafka import Producer

    if re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None:
        raise ValueError("FIXTURE_PREFIX_REQUIRED")
    route, operation = {
        "missing": ("fresh.channels", "u"),
        "wrong": ("stage_area.___", "c"),
    }[shape]
    topic = f"{prefix}.cdc_generic_fixture.{route}"
    key, value, originals = source_event(topic, prefix, operation)
    header_name = "x-foundation-cdc-generation"
    headers = [(name, v) for name, v in originals if name != header_name]
    if shape == "wrong":
        bogus = b"capture-" + b"f" * 64
        if (header_name, bogus) in originals:
            raise ValueError("FIXTURE_MARKER_NOT_ACTUALLY_CHANGED")
        headers.append((header_name, bogus))
    producer = Producer(
        {
            "bootstrap.servers": "generic-broker:9092",
            "enable.idempotence": True,
            "acks": "all",
            "message.timeout.ms": 10000,
        }
    )
    receipts = []

    def delivered(error, msg) -> None:
        if error is None and msg.topic() == topic and msg.partition() == 0:
            receipts.append(msg.offset())

    producer.produce(
        topic,
        value=value,
        key=key,
        headers=headers,
        partition=0,
        on_delivery=delivered,
    )
    if producer.flush(15) or len(receipts) != 1:
        raise ValueError("FIXTURE_MARKER_ACK_MISSING")
    return receipts[0]


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3:
            print(send_bad_marker(sys.argv[1], sys.argv[2]))
        else:
            changed, poison = send(sys.argv[1])
            print(json.dumps({"changed": changed, "poison": poison}))
    except (ValueError, RuntimeError, KeyError, TypeError):
        print("GENERIC_CDC_KAFKA_INJECTION_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
