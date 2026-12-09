"""実Kafka位置と実PostgreSQLのバッチ状態を読み取り照合する。"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from infra.cdc_control.config import ControlNames

_FIXTURE = Path("/run/generic-cdc-bootstrap")


def observe(prefix: str, offset: int, table: str) -> list[object]:
    """既存実行groupを購読せず、Topic末尾と確定点を別々に読む。"""
    import psycopg
    from confluent_kafka import Consumer, TopicPartition

    if re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None:
        raise ValueError("FIXTURE_COMMIT_OBSERVE_SCOPE")
    if table not in {"alerts", "segments", "meters", "channels", "計測点"}:
        raise ValueError("FIXTURE_TABLE_INVALID")
    route = "stage_area.___" if table == "計測点" else f"fresh.{table}"
    topic = f"{prefix}.cdc_generic_fixture.{route}"
    client = Consumer(
        {
            "bootstrap.servers": "generic-broker:9092",
            "group.id": prefix + "-generic-consumer",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
        }
    )
    try:
        part = TopicPartition(topic, 0)
        low, high = client.get_watermark_offsets(part, timeout=5)
        committed = client.committed([part], timeout=5)[0]
        if committed.error is not None or committed.offset < 0:
            raise ValueError("FIXTURE_ORIGINAL_KAFKA_POSITION_UNVERIFIED")
    finally:
        client.close()
    names = ControlNames()
    with psycopg.connect(
        host="catalog-db",
        dbname=names.database,
        user=names.reader,
        password=(_FIXTURE / "control-reader.password").read_text().strip(),
        sslmode="disable",
        connect_timeout=5,
    ) as conn:
        pg = conn.execute(
            "SELECT c.applied_offset, "
            "(SELECT b.phase FROM cdc_control.cdc_ingest_batches b "
            "WHERE b.source_id=s.source_id AND b.partition=0 "
            "AND %s BETWEEN b.first_offset AND b.last_offset) "
            "FROM cdc_control.cdc_partition_checkpoints c "
            "JOIN cdc_control.cdc_sources s USING (source_id) "
            "WHERE s.topic=%s AND c.partition=0",
            (offset, topic),
        ).fetchall()
        if len(pg) != 1:
            raise ValueError("FIXTURE_CHECKPOINT_MISSING")
    return [low, high, committed.offset, *pg[0]]


def verify_initial_snapshot(prefix: str) -> None:
    """初回5件の確定点を、後続DMLを投入する前に全表で確認する。"""
    pending = {"alerts": 1, "channels": 2, "meters": 2}
    deadline = time.monotonic() + 100
    while pending and time.monotonic() < deadline:
        for table, count in tuple(pending.items()):
            try:
                state = observe(prefix, count - 1, table)
            except ValueError as error:
                if str(error) not in {
                    "FIXTURE_ORIGINAL_KAFKA_POSITION_UNVERIFIED",
                    "FIXTURE_CHECKPOINT_MISSING",
                }:
                    raise
                continue
            if state == [0, count, count, count - 1, "kafka_committed"]:
                del pending[table]
        if pending:
            time.sleep(2)
    if pending:
        raise ValueError("FIXTURE_INITIAL_CHECKPOINTS_UNVERIFIED")
    print("GENERIC_CDC_INITIAL_CHECKPOINTS_VERIFIED")


def main(
    prefix: str, offset: int, expected: str, table: str = "meters"
) -> None:
    """待機条件が成立せず失敗した場合は成功を表示しない。"""
    if expected == "snapshot":
        verify_initial_snapshot(prefix)
        return
    if expected == "initial":
        low, high, kafka, postgres, _ = observe(prefix, 0, table)
        if low != 0 or not high == kafka == postgres + 1:
            raise ValueError("FIXTURE_BASELINE_NOT_CAUGHT_UP")
        print(high)
        return
    if expected == "reset":
        low, high, kafka, postgres, _ = observe(prefix, offset, table)
        if (low, high, kafka, postgres) != (0, offset, offset - 1, offset - 1):
            raise ValueError("FIXTURE_RESET_BOUNDARY")
        print("FIXTURE_KAFKA_RESET_POSITION_VERIFIED")
        return
    if expected == "retention":
        low, high, kafka, postgres, _ = observe(prefix, offset, table)
        if (low, high, kafka, postgres) != (
            offset + 1,
            offset + 1,
            offset,
            offset - 1,
        ):
            raise ValueError("FIXTURE_RETENTION_BOUNDARY")
        print("FIXTURE_KAFKA_RETENTION_GAP_VERIFIED")
        return
    tails = {
        "new": (offset, offset - 1, None),
        "raw": (offset, offset - 1, "polled"),
        "bronze": (offset, offset - 1, "raw_committed"),
        "before": (offset, offset, "checkpointed"),
        "after": (offset + 1, offset, "checkpointed"),
        "restored": (offset + 1, offset, "kafka_committed"),
    }
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        low, high, *state = observe(prefix, offset, table)
        if expected == "bad-marker":
            matched = state[:2] == [offset, offset - 1]
        elif expected == "outage":
            matched = state[:2] == [offset, offset - 1] and state[2] in {
                None,
                "polled",
                "raw_committed",
            }
        else:
            matched = tuple(state) == tails[expected]
        if low == 0 and high == offset + 1 and matched:
            print(f"FIXTURE_COMMIT_OBSERVATION={expected}")
            return
        time.sleep(2)
    raise ValueError("FIXTURE_COMMIT_OBSERVATION_TIMEOUT")


if __name__ == "__main__":
    import psycopg

    try:
        main(sys.argv[1], int(sys.argv[2]), sys.argv[3], *sys.argv[4:])
    except (ValueError, KeyError, IndexError, psycopg.Error):
        print("GENERIC_CDC_CONTROL_READBACK_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
