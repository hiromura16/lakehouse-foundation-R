"""合成専用。実Kafkaコミット前後にConsumerを強制終了する。"""

from __future__ import annotations

import os
import re
import sys

from infra.cdc.generic_kafka import KafkaDeliveries
from infra.cdc.generic_storage import IcebergHistory

from native import cdc


def main(prefix: str, offset: int, when: str) -> None:
    """本物のコミット境界を別プロセスで停止し、次の起動で照合する。"""
    if (
        re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None
        or offset < 0
        or when not in {"before", "after", "raw", "bronze"}
    ):
        raise ValueError("FIXTURE_COMMIT_FAULT_ARGUMENT")
    source, config, _ = cdc.settings(cdc.SETTINGS)
    if (
        source["topic_prefix"] != prefix
        or config["bootstrap.servers"] != "generic-broker:9092"
        or config["security.protocol"] != "PLAINTEXT"
    ):
        raise ValueError("FIXTURE_COMMIT_FAULT_SCOPE")
    topic = f"{prefix}.cdc_generic_fixture.fresh.meters"
    sync = KafkaDeliveries.commit

    def commit(self, expected, next_offset, *, prior):
        if (expected.topic, expected.partition) == (
            topic,
            0,
        ) and next_offset == offset + 1:
            if when == "after":
                sync(self, expected, next_offset, prior=prior)
            print(f"FIXTURE_COMMIT_CRASH={when}", flush=True)
            # コンテナを終える。finallyや自動コミットで証跡を変えない。
            os._exit(71)
        return sync(self, expected, next_offset, prior=prior)

    def storage_fault(self, kind, rows, guard):
        if kind == when and any(
            row["kafka_topic"] == topic
            and row["kafka_partition"] == 0
            and row["kafka_offset"] == offset
            for row in rows
        ):
            print(f"FIXTURE_COMMIT_CRASH={when}", flush=True)
            os._exit(71)
        return write(self, kind, rows, guard)

    if when in {"raw", "bronze"}:
        write = IcebergHistory.append
        IcebergHistory.append = storage_fault
    else:
        KafkaDeliveries.commit = commit
    cdc.main()


if __name__ == "__main__":
    try:
        main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
    except (IndexError, KeyError, ValueError):
        raise SystemExit("FIXTURE_COMMIT_FAULT_INVALID") from None
