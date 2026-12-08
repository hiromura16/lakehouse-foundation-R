"""隔離復元済み制御DBと外部証跡を読み取りだけで照合する。"""

import json
from contextlib import contextmanager

from infra.cdc_control.backup import (
    _TABLES,
    _counts,
    _identity,
    _migration,
    _require_idle,
)
from infra.cdc_control.config import ControlNames, namespace_identifier
from infra.cdc_control.model import HEX, ControlError, checked

_LIMIT = 128
_FORMAT = "foundation-r-cdc-restore-complete-v1"


def restored_boundary(conn, *, reader, names=None):
    """DB自身の恒久的な復元完了印と、対象・役割の現在境界を照合する。"""
    code = "CONTROL_RESTORED_BOUNDARY_UNVERIFIED"
    identity = _identity(conn, code)
    row = conn.execute(
        "SELECT d.datconnlimit, pg_catalog.pg_get_userbyid(d.datdba), "
        "pg_catalog.obj_description(n.oid,'pg_namespace'), "
        "NOT EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity "
        "WHERE datid=d.oid AND pid<>pg_catalog.pg_backend_pid()), "
        "pg_catalog.pg_get_userbyid(n.nspowner) "
        "FROM pg_catalog.pg_database d CROSS JOIN pg_catalog.pg_namespace n "
        "WHERE d.datname=current_database() AND n.nspname='cdc_control'"
    ).fetchone()
    if (
        row is None
        or row[0] != 1
        or row[3] is not True
        or not isinstance(row[2], str)
        or len(row[2]) > 4096
    ):
        raise ControlError(code)
    try:
        proof = json.loads(row[2])
        scoped = ControlNames(
            proof["target"], proof["migrator"], proof["app"], proof["reader"]
        )
        origin = namespace_identifier(proof["origin"])
        parts = proof["migration"]
        counts = proof["counts"]
        checked(proof["archive_sha256"], HEX)
        if (
            set(proof)
            != {
                "format",
                "origin",
                "origin_oid",
                "target",
                "target_oid",
                "cluster",
                "pg_major",
                "migrator",
                "app",
                "reader",
                "archive_sha256",
                "migration",
                "counts",
            }
            or proof["format"] != _FORMAT
            or type(proof["origin_oid"]) is not int
            or not 0 < proof["origin_oid"] < 1 << 32
            or type(proof["target_oid"]) is not int
            or not isinstance(origin, str)
            or not scoped.database.startswith(origin + "_restore_")
            or not origin
            or proof["origin_oid"] == identity.database_oid
            or proof["target_oid"] != identity.database_oid
            or proof["cluster"] != identity.cluster_id
            or proof["pg_major"] != identity.pg_major
            or scoped.database != identity.database
            or row[1] != scoped.migrator
            or row[4] != scoped.migrator
            or (names is not None and names != scoped)
            or (reader and identity.role != scoped.reader)
            or not isinstance(parts, list)
            or len(parts) != 2
            or not isinstance(counts, dict)
            or set(counts) != set(_TABLES)
            or any(type(x) is not int or x < 0 for x in counts.values())
        ):
            raise ControlError(code)
        actual_origin = conn.execute(
            "SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=%s",
            (origin,),
        ).fetchone()
        if actual_origin != (proof["origin_oid"],):
            raise ControlError(code)
        login = conn.execute(
            "SELECT rolname,rolcanlogin,rolsuper,rolcreaterole,rolcreatedb,"
            "rolreplication,rolbypassrls,rolinherit, EXISTS (SELECT 1 FROM "
            "pg_catalog.pg_auth_members m WHERE m.member=r.oid "
            "OR m.roleid=r.oid) FROM pg_catalog.pg_roles r "
            "WHERE rolname=ANY(%s)",
            (list(scoped.roles),),
        ).fetchall()
        expected = {
            role: role == scoped.reader and reader for role in scoped.roles
        }
        reader_grants = conn.execute(
            "SELECT NOT has_schema_privilege(%s,'cdc_control','CREATE') "
            "AND NOT EXISTS (SELECT 1 FROM unnest(%s::text[]) AS t(name) "
            "WHERE NOT has_table_privilege(%s,'cdc_control.'||name,'SELECT') "
            "OR has_table_privilege(%s,'cdc_control.'||name,"
            "'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'))",
            (scoped.reader, list(_TABLES), scoped.reader, scoped.reader),
        ).fetchone()
        if (
            reader_grants != (True,)
            or len(login) != 3
            or {x[0]: x[1] for x in login} != expected
            or any(any(x[2:]) for x in login)
            or tuple(parts) != _migration(conn)
            or counts != _counts(conn)
        ):
            raise ControlError(code)
    except (KeyError, ValueError, TypeError) as exc:
        if isinstance(exc, ControlError):
            raise
        raise ControlError(code) from None
    return scoped


@contextmanager
def readonly(conn):
    """一つのセッションの同一スナップショット内だけで検査する。"""
    _require_idle(conn)
    with conn.transaction():
        conn.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        )
        yield


class EvidenceGuard:
    """書込ロックを取らず、読取りsessionが継続していると確認する。"""

    def __init__(self, conn):
        self.conn = conn

    def assert_held(self):
        """途中の再接続およびトランザクション終了を拒否する。"""
        if self.conn.closed or int(self.conn.info.transaction_status) != 2:
            raise ControlError("CONTROL_RESTORED_BOUNDARY_UNVERIFIED")


def reconcile(conn, sources, storage, broker):
    """復元済み位置を照合する。再割当て・変更・昇格はしない。"""
    from infra.cdc.generic_contract import BoundaryError
    from infra.cdc.generic_runtime import Ingestor, _committed, _source
    from infra.cdc_control.store import (
        _CP_FIELDS,
        _SOURCE_FIELDS,
        _checkpoint,
    )
    from infra.cdc_control.store import (
        _source as stored_source,
    )

    code = "CONTROL_RESTORED_SCOPE_UNVERIFIED"
    chosen = {source.source_id: source for source in sources}
    if not 0 < len(chosen) == len(sources) <= _LIMIT:
        raise ControlError(code)

    with readonly(conn):
        restored_boundary(conn, reader=True)
        guard = EvidenceGuard(conn)
        state = conn.execute(
            f"SELECT {_SOURCE_FIELDS} FROM cdc_control.cdc_sources "
            "ORDER BY source_id LIMIT %s",
            (_LIMIT + 1,),
        ).fetchall()
        cps = conn.execute(
            f"SELECT {_CP_FIELDS} FROM cdc_control.cdc_partition_checkpoints "
            "ORDER BY source_id,partition LIMIT %s",
            (_LIMIT + 1,),
        ).fetchall()
        if (
            {row[0] for row in state} != set(chosen)
            or {row[0] for row in cps} != set(chosen)
            or len(cps) > _LIMIT
        ):
            raise ControlError(code)
        pending = conn.execute(
            "SELECT EXISTS (SELECT 1 FROM cdc_control.cdc_ingest_batches "
            "WHERE phase <> 'kafka_committed')"
        ).fetchone()
        if pending != (False,):
            raise ControlError("CONTROL_RESTORED_PENDING_BATCH")
        registered = {row[0]: stored_source(row) for row in state}
        partition_map = {key: set() for key in chosen}
        for row in cps:
            partition_map[row[0]].add(row[1])
        for key, source in chosen.items():
            if broker.partition_ids(source.topic) != partition_map[key]:
                raise ControlError(code)
        inspector = Ingestor(sources, None, storage, None)
        prior = []
        for row in cps:
            cp = _checkpoint(row)
            source = chosen[cp.source_id]
            old = registered[cp.source_id]
            current = broker.describe(source.topic, cp.partition)
            if (
                old.source != _source(source, current)
                or old.status != "active"
            ):
                raise ControlError(code)
            inspector._saved_check(cp, current)
            inspector._iceberg(cp, guard)
            inspector._verify_checkpoint_content(source, current, cp, guard)
            expected = cp.offset + 1
            if not current.low <= expected <= current.high:
                raise BoundaryError("KAFKA_RETENTION_GAP_OR_RESET")
            if _committed(current) != expected:
                raise BoundaryError("KAFKA_CHECKPOINT_DIVERGED")
            prior.append((source, current, cp))
        # 照合中にBrokerや表の境界が変わっていれば成功としない。
        for source, current, cp in prior:
            if broker.describe(source.topic, cp.partition) != current:
                raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")
            inspector._iceberg(cp, guard)
        for key, source in chosen.items():
            if broker.partition_ids(source.topic) != partition_map[key]:
                raise ControlError("CONTROL_RESTORED_EVIDENCE_CHANGED")
        return len(prior)


def inspection_broker(settings, group_id):
    """購読なしで、選択Topicの現在の全partitionを別照合する。"""
    from confluent_kafka import TopicCollection

    from infra.cdc.generic_contract import BoundaryError
    from infra.cdc.generic_kafka import KafkaDeliveries, _canonical_topic_id

    class InspectionBroker(KafkaDeliveries):
        """既存の読み取りアダプターへ、範囲の検査だけを足す。"""

        def partition_ids(self, topic):
            """Kafkaが返した正確なTopicのpartition集合を読む。"""
            try:
                info = self._admin.describe_topics(
                    TopicCollection([topic]), request_timeout=self._timeout
                )[topic].result(timeout=self._timeout)
                _canonical_topic_id(info.topic_id)
                ids = [part.id for part in info.partitions]
                if (
                    info.name != topic
                    or not 0 < len(ids) <= _LIMIT
                    or len(set(ids)) != len(ids)
                    or any(
                        type(x) is not int or not 0 <= x < 1 << 31 for x in ids
                    )
                ):
                    raise BoundaryError("TOPIC_ID_UNVERIFIED")
                return set(ids)
            except BoundaryError:
                raise
            except Exception:
                raise BoundaryError("KAFKA_METADATA_UNAVAILABLE") from None

    return InspectionBroker(settings, group_id)
