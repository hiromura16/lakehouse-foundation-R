"""合成の復元照合を挟んだ全CDC証跡を、別の読取接続で固定する。"""

import hashlib
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

_STAGE = Path("/run/generic-cdc-bootstrap")
_ORIGINAL = "foundation_r_cdc_control"
_RESTORED = "foundation_r_cdc_control_restore_check"
_RESTORED_ROLES = {
    "foundation_r_cdc_restore_app": False,
    "foundation_r_cdc_restore_migrator": False,
    "foundation_r_cdc_restore_reader": True,
}
_TABLES = (
    "schema_migrations",
    "cdc_sources",
    "cdc_partition_checkpoints",
    "cdc_ingest_batches",
    "cdc_source_blocks",
    "cdc_failures",
    "cdc_replay_runs",
)


def pg_observe(database: str, role: str, secret_file: str) -> dict:
    """読取専用トランザクションで全管理表と権限の観測を採る。"""
    import psycopg
    from psycopg import sql

    credentials = (_STAGE / secret_file).read_text(encoding="utf-8").strip()
    with psycopg.connect(
        host="catalog-db",
        dbname=database,
        user=role,
        password=credentials,
        sslmode="disable",
        connect_timeout=5,
        options="-c statement_timeout=10000",
    ) as conn:
        conn.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        )
        checks = conn.execute(
            "SELECT current_database(),current_user,"
            "current_setting('transaction_read_only'),"
            "d.datconnlimit, NOT EXISTS (SELECT 1 "
            "FROM pg_catalog.pg_stat_activity "
            "WHERE datid=d.oid AND pid<>pg_catalog.pg_backend_pid()) "
            "FROM pg_catalog.pg_database AS d WHERE datname=current_database()"
        ).fetchone()
        if not checks or checks[:3] != (database, role, "on"):
            raise ValueError("FIXTURE_RESTORE_OBSERVER_DATABASE_MISMATCH")
        reader_expiry = None
        if database == _RESTORED:
            roles = dict(
                conn.execute(
                    "SELECT rolname,rolcanlogin FROM pg_catalog.pg_roles "
                    "WHERE rolname=ANY(%s)",
                    (list(_RESTORED_ROLES),),
                ).fetchall()
            )
            if checks[3:] != (1, True) or roles != _RESTORED_ROLES:
                raise ValueError("FIXTURE_RESTORE_READER_BOUNDARY_MISMATCH")
            expiry = conn.execute(
                "SELECT (EXTRACT(epoch FROM rolvaliduntil))::text,"
                "isfinite(rolvaliduntil) AND rolvaliduntil>clock_timestamp() "
                "AND rolvaliduntil<=clock_timestamp() + INTERVAL '15 minutes' "
                "FROM pg_catalog.pg_roles WHERE rolname=%s",
                (role,),
            ).fetchone()
            if not expiry or expiry[1] is not True:
                raise ValueError("FIXTURE_RESTORE_READER_WINDOW_UNVERIFIED")
            reader_expiry = expiry[0]
        fingerprints = {}
        for name in _TABLES:
            observations = conn.execute(
                sql.SQL(
                    "SELECT to_jsonb(t)::text FROM cdc_control.{} t "
                    "ORDER BY to_jsonb(t)::text LIMIT 1001"
                ).format(sql.Identifier(name))
            ).fetchall()
            if len(observations) > 1000:
                raise ValueError("FIXTURE_RESTORE_OBSERVER_TABLE_TOO_LARGE")
            encoded = json.dumps(observations, separators=(",", ":")).encode()
            fingerprints[name] = hashlib.sha256(encoded).hexdigest()
        control_offset = conn.execute(
            "SELECT s.topic,c.partition,c.applied_offset,c.generation "
            "FROM cdc_control.cdc_partition_checkpoints AS c "
            "JOIN cdc_control.cdc_sources AS s USING(source_id) "
            "ORDER BY s.topic,c.partition LIMIT 6"
        ).fetchall()
        if len(control_offset) != 5 or any(
            observed[1] != 0 for observed in control_offset
        ):
            raise ValueError("FIXTURE_RESTORE_OBSERVER_PARTITION_MISMATCH")
        return {
            "tables": fingerprints,
            "checkpoints": control_offset,
            "reader_expiry": reader_expiry,
        }


def verify_positions(original, restored, kafka, expected: str) -> None:
    """一致とstaleのfixtureがコマンドの結果と独立して成立する。"""
    offsets = {
        (position["topic"], position["partition"]): position["committed"]
        for position in kafka
    }
    old = {
        (topic, part): applied + 1
        for topic, part, applied, _ in original["checkpoints"]
    }
    restored_positions = {
        (topic, part): applied + 1
        for topic, part, applied, _ in restored["checkpoints"]
    }
    if (
        len(offsets) != 5
        or offsets != old
        or offsets.keys() != restored_positions.keys()
    ):
        raise ValueError("FIXTURE_RESTORE_OBSERVER_BROKER_DIVERGED")
    delta = {
        key: value - restored_positions[key] for key, value in old.items()
    }
    changes = {key[0]: change for key, change in delta.items() if change}
    if (
        expected == "matches"
        and not changes
        or expected == "stale"
        and len(changes) == 1
        and all(
            topic.endswith(".fresh.meters") and change == 1
            for topic, change in changes.items()
        )
    ):
        return
    raise ValueError("FIXTURE_RESTORE_OBSERVER_CASE_MISMATCH")


def main(prefix: str, expected: str) -> dict:
    """PG、Kafka、Icebergを閲覧だけし、ローカル比較用の受領を返す。"""
    from infra.cdc.generic_kafka import KafkaDeliveries
    from native import cdc

    config, kafka, _ = cdc.settings(cdc.SETTINGS)
    if (
        re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None
        or config["topic_prefix"] != prefix
        or kafka["bootstrap.servers"] != "generic-broker:9092"
    ):
        raise ValueError("FIXTURE_RESTORE_OBSERVER_SCOPE_MISMATCH")
    original = pg_observe(
        _ORIGINAL, "foundation_r_cdc_control_reader", "control-reader.password"
    )
    restored = pg_observe(
        _RESTORED, "foundation_r_cdc_restore_reader", "restore-reader.password"
    )
    broker = KafkaDeliveries(kafka, config["group_id"])
    try:
        sources = cdc.sources_from_config(
            cdc.load_table_config(cdc.TABLES), prefix
        )
        offsets = [
            asdict(broker.describe(topic, 0))
            for topic in sorted(source.topic for source in sources)
        ]
    finally:
        broker.close()
    verify_positions(original, restored, offsets, expected)
    catalog = cdc.open_catalog()
    namespace = config["iceberg_namespace"]
    iceberg = {}
    for suffix in (
        "raw_cdc.delivery_history",
        "bronze_cdc.change_events",
        "quarantine_cdc.invalid_events",
    ):
        table = catalog.load_table(f"{namespace}_{suffix}")
        snapshot = table.current_snapshot()
        if snapshot is None:
            raise ValueError("FIXTURE_RESTORE_OBSERVER_SNAPSHOT_MISSING")
        iceberg[suffix] = (
            str(UUID(str(table.metadata.table_uuid))),
            snapshot.snapshot_id,
        )
    return {
        "original": original,
        "restored": restored,
        "kafka": offsets,
        "iceberg": iceberg,
    }


if __name__ == "__main__":
    try:
        print(
            json.dumps(
                main(sys.argv[1], sys.argv[2]),
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except Exception:
        print("GENERIC_CDC_RESTORE_OBSERVER_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
