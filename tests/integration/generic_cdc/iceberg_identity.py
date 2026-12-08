"""合成障害境界のIceberg実UUIDとsnapshot IDを独立読取りする。"""

import json
import re
import sys
from uuid import UUID


def identity(namespace: str) -> list[list[str | int | None]]:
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
            [
                str(UUID(str(table.metadata.table_uuid))),
                snapshot.snapshot_id,
                snapshot.parent_snapshot_id,
            ]
        )
    return result


def compare(before: list, observed: list, case: str) -> None:
    """Raw/Bronze別に同一snapshotか、直系のappend1回だけを認める。"""
    advance = {
        "raw": (False, False),
        "bronze": (True, False),
        "before": (True, True),
        "after": (True, True),
        "outage": (False, False),
        "recover-raw": (True, True),
        "recover-bronze": (False, True),
        "recover-before": (False, False),
        "recover-after": (False, False),
        "recover-outage": (True, True),
    }[case]
    if len(before) != 2 or len(observed) != 2:
        raise ValueError("FIXTURE_ICEBERG_RECEIPT_INCOMPLETE")
    for old, new, changed in zip(before, observed, advance, strict=True):
        old_uuid, old_snapshot, old_parent = old
        new_uuid, new_snapshot, new_parent = new
        if old_uuid != new_uuid:
            raise ValueError("FIXTURE_ICEBERG_TABLE_REPLACED")
        if (
            type(old_snapshot) is not int
            or old_snapshot <= 0
            or type(new_snapshot) is not int
            or new_snapshot <= 0
        ):
            raise ValueError("FIXTURE_ICEBERG_SNAPSHOT_INVALID")
        if changed:
            if new_snapshot == old_snapshot or new_parent != old_snapshot:
                raise ValueError("FIXTURE_ICEBERG_PARENT_MISMATCH")
        elif new_snapshot != old_snapshot or new_parent != old_parent:
            raise ValueError("FIXTURE_ICEBERG_UNEXPECTED_SNAPSHOT_CHANGE")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "compare":
            compare(json.loads(sys.argv[2]), json.load(sys.stdin), sys.argv[3])
        else:
            print(json.dumps(identity(sys.argv[1]), separators=(",", ":")))
    except Exception:
        print("FIXTURE_ICEBERG_BOUNDARY_READBACK_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
