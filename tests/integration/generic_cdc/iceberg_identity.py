"""合成障害境界のIceberg実UUIDとsnapshot IDを独立読取りする。"""

import json
import re
import sys
from uuid import UUID


def identity(namespace: str) -> list[list[str | int]]:
    """PyIcebergでREST Catalogから現時点のメタデータを読み取る。"""
    from native import cdc

    settings, kafka, _ = cdc.settings(cdc.SETTINGS)
    if (
        not re.fullmatch(r"generic_e2e_[0-9]+_[0-9]+", namespace)
        or settings["iceberg_namespace"] != namespace
        or kafka["bootstrap.servers"] != "generic-broker:9092"
    ):
        raise ValueError("FIXTURE_NAMESPACE_MISMATCH")
    catalog = cdc.open_catalog()
    result = []
    for suffix in ("raw_cdc.delivery_history", "bronze_cdc.change_events"):
        name = f"{namespace}_{suffix}"
        table = catalog.load_table(name)
        snapshot = table.current_snapshot()
        if snapshot is None or snapshot.snapshot_id <= 0:
            raise ValueError("FIXTURE_BASELINE_SNAPSHOT_MISSING")
        result.append(
            [str(UUID(str(table.metadata.table_uuid))), snapshot.snapshot_id]
        )
    return result


def compare(before: list, recovered: list) -> None:
    """別テーブルへのすり替えや、復帰時の保存漏れを拒否する。"""
    if len(before) != 2 or len(recovered) != 2:
        raise ValueError("FIXTURE_ICEBERG_RECEIPT_INCOMPLETE")
    for (old_uuid, old_snapshot), (new_uuid, new_snapshot) in zip(
        before, recovered, strict=True
    ):
        if old_uuid != new_uuid or old_snapshot == new_snapshot:
            raise ValueError("FIXTURE_ICEBERG_RECOVERY_IDENTITY_MISMATCH")
        if not isinstance(new_snapshot, int) or new_snapshot <= 0:
            raise ValueError("FIXTURE_ICEBERG_RECOVERY_SNAPSHOT_INVALID")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "compare":
            compare(json.loads(sys.argv[2]), json.load(sys.stdin))
        else:
            print(json.dumps(identity(sys.argv[1]), separators=(",", ":")))
    except Exception:
        print("FIXTURE_ICEBERG_BOUNDARY_READBACK_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
