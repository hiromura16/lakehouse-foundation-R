"""実Rawから限定範囲を別Iceberg名前空間へ二度再構築する。"""

from __future__ import annotations

import hashlib
import re
import sys

from infra.cdc.generic_replay import ReplayRequest, replay_history
from infra.cdc_control.config import ControlSettings
from infra.cdc_control.store import PostgresControlStore

from native import cdc


def main(prefix: str) -> int:
    """現用checkpointを変更せず、履歴の同一範囲を再構築する。"""
    source_config, kafka, control_config = cdc.settings(cdc.SETTINGS)
    if (
        re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None
        or source_config["topic_prefix"] != prefix
        or kafka["bootstrap.servers"] != "generic-broker:9092"
    ):
        raise ValueError("FIXTURE_REPLAY_SCOPE_MISMATCH")
    topic = f"{prefix}.cdc_generic_fixture.fresh.meters"
    config = cdc.load_table_config(cdc.TABLES)
    sources = cdc.sources_from_config(config, prefix)
    source = next(item for item in sources if item.topic == topic)
    control = PostgresControlStore(
        connect=ControlSettings.from_mapping(control_config).connect
    )
    checkpoint = control.load_checkpoint(source.source_id, 0)
    if checkpoint is None or checkpoint.offset < 1 or checkpoint.raw is None:
        raise ValueError("FIXTURE_REPLAY_ORIGINAL_NOT_DURABLE")
    scope = (
        source.source_id,
        checkpoint.cluster_id,
        checkpoint.topic_id,
        0,
        0,
        1,
        checkpoint.raw.table_uuid,
        checkpoint.raw.snapshot_id,
    )
    namespace = ReplayRequest.namespace_for(*scope)
    catalog = cdc.open_catalog()
    receipts = []
    for attempt in (1, 2):
        identity = f"{namespace}-fixture-attempt-{attempt}".encode("ascii")
        request = ReplayRequest(
            hashlib.sha256(identity).hexdigest(),
            *scope[:6],
            checkpoint.generation,
            *scope[6:],
            namespace,
        )
        receipts.append(
            replay_history(
                source=source,
                request=request,
                control=control,
                catalog=catalog,
                live_namespace=source_config["iceberg_namespace"],
            )
        )
    if (
        receipts[0].bronze_count != 2
        or receipts[0].quarantine_count != 0
        or receipts[0].bronze != receipts[1].bronze
        or control.load_checkpoint(source.source_id, 0) != checkpoint
    ):
        raise ValueError("FIXTURE_REPLAY_HISTORY_OR_CHECKPOINT_CHANGED")
    print("GENERIC_CDC_RAW_BOUNDED_REPLAY_PASS")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1]))
    except Exception as error:
        print("GENERIC_CDC_REPLAY_FAILURE=" + type(error).__name__)
        raise SystemExit(1) from None
