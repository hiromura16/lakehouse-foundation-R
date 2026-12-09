"""使い捨てローカル入口から、Trinoと実Icebergの結果を検査する。"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from silver_views import (
    Source,
    current_sql,
    history_sql,
    verify_key_routing_sql,
)


class NoRedirect(HTTPRedirectHandler):
    """Trinoの応答を外部の接続先に追従させない。"""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        """専用入口であってもHTTPリダイレクトには従わない。"""
        return None


class ReadbackError(RuntimeError):
    """入力データや資格情報を含まない検査失敗。"""


_INTERNAL_HOST = "trino-generic-cdc"
_INTERNAL_PORT = 8080
_INTERNAL_ENDPOINT = f"http://{_INTERNAL_HOST}:{_INTERNAL_PORT}"


class MissingIceberg(ReadbackError):
    """明示されたIceberg名前空間・表がまだ見えない。"""


def checked_origin(
    url: str, *, isolated_network: bool = False
) -> tuple[str, int]:
    """明示した隔離DNSか、検査用ループバックの同一入口だけを許可。"""
    parts = urlsplit(url)
    try:
        port = parts.port
        if isolated_network:
            valid_host = parts.hostname == _INTERNAL_HOST and (
                port == _INTERNAL_PORT
            )
        else:
            valid_host = ipaddress.ip_address(parts.hostname or "").is_loopback
    except ValueError:
        valid_host = False
        port = None
    if (
        parts.scheme != "http"
        or not valid_host
        or not port
        or port < 1024
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ReadbackError(
            "検査入口は合成専用の固定DNSかループバックに限定してください"
        )
    return str(parts.hostname), port


class Trino:
    """短いタイムアウトでSQLを送信し、同じ入口のnextUriを読む。"""

    def __init__(
        self, endpoint: str, *, isolated_network: bool = False
    ) -> None:
        self.isolated_network = isolated_network
        self.origin = checked_origin(
            endpoint, isolated_network=self.isolated_network
        )
        if urlsplit(endpoint).path not in {"", "/"}:
            raise ReadbackError("Trino入口にはパスを指定しません")
        self.endpoint = endpoint.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def query(
        self, sql: str, deadline: float | None = None
    ) -> list[list[Any]]:
        """1件の問合せを送信し、失敗時は固定ラベルだけを返す。"""
        next_url = self.endpoint + "/v1/statement"
        data = sql.encode("utf-8")
        rows = []
        for _ in range(240):
            path = urlsplit(next_url).path
            if checked_origin(
                next_url, isolated_network=self.isolated_network
            ) != self.origin or not (
                path == "/v1/statement" or path.startswith("/v1/statement/")
            ):
                raise ReadbackError("Trinoページング境界の不一致")
            request = Request(
                next_url,
                data=data,
                headers={
                    "X-Trino-User": "synthetic-cdc-e2e",
                    "Content-Type": "text/plain; charset=utf-8",
                },
            )
            try:
                remaining = (
                    10 if deadline is None else deadline - time.monotonic()
                )
                if remaining <= 0:
                    raise ReadbackError("Trinoの問合せ待機上限")
                with self.opener.open(
                    request, timeout=min(10, remaining)
                ) as response:
                    body = response.read(8 * 1024 * 1024 + 1)
            except HTTPError as exc:
                raise ReadbackError(f"TrinoのHTTPエラー {exc.code}") from None
            if len(body) > 8 * 1024 * 1024:
                raise ReadbackError("Trino応答サイズが上限を超えました")
            reply = json.loads(body)
            if "error" in reply:
                details = reply["error"]
                if isinstance(details, dict) and details.get("errorName") in (
                    "TABLE_NOT_FOUND",
                    "SCHEMA_NOT_FOUND",
                ):
                    raise MissingIceberg(
                        "Trinoに対象Iceberg表がまだありません"
                    )
                code = (
                    details.get("errorCode")
                    if isinstance(details, dict)
                    else None
                )
                if type(code) is not int or not 0 <= code <= 2**31 - 1:
                    raise ReadbackError("Trinoの問合せエラー code=unknown")
                raise ReadbackError(f"Trinoの問合せエラー code={code}")
            rows.extend(reply.get("data", []))
            if not reply.get("nextUri"):
                return rows
            data = None
            next_url = reply["nextUri"]
        raise ReadbackError("Trinoのページング上限に達しました")


def require(actual: Any, expected: Any, label: str) -> None:
    """生データをログに出さず、具体的な判定項目を返す。"""
    if actual != expected:
        raise ReadbackError(f"受入不合格: {label}")


def wait_for(
    trino: Trino, sql: str, expected: Any, deadline: float, label: str
) -> None:
    """ストリーミング結果を制限時間内で待つ。"""
    outcome = "NOT_CHECKED"
    while time.monotonic() < deadline:
        try:
            if trino.query(sql, deadline=deadline) == expected:
                return
            outcome = "ROWS_NOT_YET_EXPECTED"
        except MissingIceberg:
            outcome = "ICEBERG_TABLE_OR_SCHEMA_NOT_FOUND"
        except ReadbackError:
            outcome = "SQL_OR_PROTOCOL"
        except (URLError, TimeoutError):
            outcome = "CONNECTION_OR_TIMEOUT"
        except (ValueError, AttributeError, TypeError):
            outcome = "RESPONSE_FORMAT"
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    raise ReadbackError(f"待機上限: {label} ({outcome})")


def assert_unique_event_ids(trino: Trino, namespace: str) -> None:
    """終了時にRaw/Bronzeを全件比較し、空・NULL・同層内重複を拒否する。"""
    for layer, table in (
        ("Raw", "raw_cdc.delivery_history"),
        ("Bronze", "bronze_cdc.change_events"),
    ):
        result = trino.query(
            "SELECT count(*) > 0 AND count(*) = count(DISTINCT event_id) "
            f"FROM lake.{namespace}_{table}"
        )
        require(result, [[True]], f"{layer}の全イベントID一意性")


def assert_snapshot(
    trino: Trino, prefix: str, namespace: str, deadline: float
) -> None:
    """書込み前にKafka由来の初期5件をRawとBronzeで照合する。"""
    wait_for(
        trino,
        "SELECT kafka_topic, kafka_partition, kafka_offset "
        f"FROM lake.{namespace}_raw_cdc.delivery_history "
        "ORDER BY kafka_topic, kafka_partition, kafka_offset",
        [
            [f"{prefix}.cdc_generic_fixture.fresh.{table}", 0, offset]
            for table, count in (("alerts", 1), ("channels", 2), ("meters", 2))
            for offset in range(count)
        ],
        deadline,
        "Raw初回スナップショット5件のKafka座標",
    )
    wait_for(
        trino,
        "SELECT source_table, count(*), count(primary_key_json) "
        f"FROM lake.{namespace}_bronze_cdc.change_events "
        "WHERE source_database='cdc_generic_fixture' AND operation='r' "
        "GROUP BY source_table ORDER BY source_table",
        [["alerts", 1, 0], ["channels", 2, 2], ["meters", 2, 2]],
        deadline,
        "単一・複合・主キーなしのスナップショット",
    )
    require(
        trino.query(
            "SELECT count(*) = count(DISTINCT event_id) "
            f"FROM lake.{namespace}_bronze_cdc.change_events"
        ),
        [[True]],
        "BronzeイベントIDの一意性",
    )
    require(
        trino.query(
            "SELECT source_table, "
            "json_extract_scalar(after_json, '$.meter_id'), "
            "json_extract_scalar(after_json, '$.channel_id'), "
            "json_extract_scalar(after_json, '$.label') "
            f"FROM lake.{namespace}_bronze_cdc.change_events "
            "WHERE source_database='cdc_generic_fixture' AND operation='r' "
            "ORDER BY source_table, 2, 3"
        ),
        [
            ["alerts", None, None, "初期警報"],
            ["channels", "101", "1", "CH1"],
            ["channels", "101", "2", "CH2"],
            ["meters", "101", None, "初回"],
            ["meters", "102", None, "後で削除"],
        ],
        "初期5件の行識別子と値",
    )
    meter = Source(
        prefix, "cdc_generic_fixture", "fresh", "meters", ("meter_id",), True
    )
    require(
        trino.query(
            verify_key_routing_sql(
                meter, bronze_schema=f"{namespace}_bronze_cdc"
            )
        ),
        [[0]],
        "鍵の配送先",
    )


def assert_stream(
    trino: Trino, prefix: str, namespace: str, deadline: float
) -> None:
    """I/U/D、tombstoneと最新状態をTrinoで確認する。"""
    wait_for(
        trino,
        f"SELECT count(*) FROM lake.{namespace}_bronze_cdc.change_events "
        "WHERE source_database='cdc_generic_fixture' "
        "AND source_table='meters' AND operation='tombstone'",
        [[1]],
        deadline,
        "業務削除と別のtombstone",
    )
    require(
        trino.query(
            "SELECT operation, count(*) "
            f"FROM lake.{namespace}_bronze_cdc.change_events "
            "WHERE source_table='meters' AND "
            "source_database='cdc_generic_fixture' "
            "GROUP BY operation ORDER BY operation"
        ),
        [["c", 1], ["d", 1], ["r", 2], ["tombstone", 1], ["u", 1]],
        "metersの標準CDC全操作",
    )
    bronze = f"{namespace}_bronze_cdc"
    silver = f"{namespace}_silver_cdc"
    trino.query(f"CREATE SCHEMA IF NOT EXISTS lake.{silver}")
    sources = (
        ("meters", ("meter_id",)),
        ("channels", ("meter_id", "channel_id")),
    )
    for name, key_columns in sources:
        source = Source(
            prefix, "cdc_generic_fixture", "fresh", name, key_columns, True
        )
        require(
            trino.query(verify_key_routing_sql(source, bronze_schema=bronze)),
            [[0]],
            "鍵が複数履歴に分岐していないこと",
        )
        fields = tuple((key, "INTEGER") for key in key_columns)
        fields += (("label", "VARCHAR"),)
        if name == "meters":
            fields += (("reading", "DECIMAL(12,3)"),)
        trino.query(
            current_sql(
                source, fields, bronze_schema=bronze, silver_schema=silver
            )
        )
        trino.query(
            history_sql(
                source, fields, bronze_schema=bronze, silver_schema=silver
            )
        )
        view = f"lake.{silver}.{source.view_prefix}"
        if name == "meters":
            require(
                trino.query(
                    f"SELECT meter_id, label, CAST(reading AS VARCHAR) "
                    f"FROM {view}_current_v "
                    "ORDER BY meter_id"
                ),
                [[101, "更新", "6.750"], [103, "新規", "3.250"]],
                "削除された主キーは消え、最新値になること",
            )
            require(
                trino.query(
                    f"SELECT before_row.label, after_row.label "
                    f"FROM {view}_history WHERE operation='u'"
                ),
                [["初回", "更新"]],
                "Typed Historyで更新前後が読めること",
            )
        else:
            require(
                trino.query(
                    f"SELECT meter_id, channel_id, label FROM {view}_current_v"
                ),
                [[101, 2, "CH2更新"]],
                "複合主キーが同一親IDでも区別されること",
            )
    require(
        trino.query(
            f"SELECT count(*) FROM lake.{namespace}_bronze_cdc.change_events "
            "WHERE source_table='alerts' AND operation='c' "
            "AND primary_key_json IS NULL"
        ),
        [[1]],
        "主キーなし表の履歴が残ること",
    )


def assert_expanded(
    trino: Trino, namespace: str, prefix: str, deadline: float
) -> None:
    """新しい対象表とnullable列をデータで確認する。"""
    wait_for(
        trino,
        f"SELECT count(*) FROM lake.{namespace}_bronze_cdc.change_events "
        "WHERE source_database='cdc_generic_fixture' "
        "AND source_table='segments' AND operation IN ('r', 'c')",
        [[2]],
        deadline,
        "新規ソースsegments",
    )
    require(
        trino.query(
            "SELECT json_extract_scalar(after_json, '$.annotation') "
            f"FROM lake.{namespace}_bronze_cdc.change_events "
            "WHERE source_table='segments' AND operation IN ('r','c') "
            "ORDER BY kafka_offset"
        ),
        [["追記"], [None]],
        "nullable列の値とNULL",
    )

    wait_for(
        trino,
        "SELECT source_schema, source_table, kafka_topic, "
        "json_extract_scalar(after_json, '$.label') "
        f"FROM lake.{namespace}_bronze_cdc.change_events "
        "WHERE source_schema='stage area' AND source_table='計測点' "
        "AND ends_with(kafka_topic, '.stage_area.___')",
        [
            [
                "stage area",
                "計測点",
                f"{prefix}.cdc_generic_fixture.stage_area.___",
                "空白schemaと日本語表",
            ]
        ],
        deadline,
        "DB上の空白schema・Unicode表とKafka名が混同されないこと",
    )


def assert_boundary_rows(
    trino: Trino, namespace: str, offset: int, stage: str
) -> None:
    """故障直後のRaw／Bronze有無と復旧後の各1件を確認する。"""
    expected = {
        "raw": (0, 0),
        "outage": (0, 0),
        "bronze": (1, 0),
        "before": (1, 1),
        "after": (1, 1),
        "restored": (1, 1),
    }[stage]
    predicates = (
        "WHERE ends_with(kafka_topic, '.meters') AND kafka_partition=0 "
        f"AND kafka_offset={offset}"
    )
    for table, count in zip(
        (
            f"{namespace}_raw_cdc.delivery_history",
            f"{namespace}_bronze_cdc.change_events",
        ),
        expected,
        strict=True,
    ):
        actual = trino.query(f"SELECT count(*) FROM lake.{table} {predicates}")
        require(actual, [[count]], "障害境界のRaw／Bronze保存数")


def assert_bad_marker(
    trino: Trino, namespace: str, prefix: str, offset: int, shape: str
) -> None:
    """異常な世代では原本と理由だけを保存し、Bronzeへ流さない。"""
    route, reason = {
        "missing": ("fresh.channels", "CAPTURE_ATTESTATION_MISSING"),
        "wrong": ("stage_area.___", "CAPTURE_GENERATION_CHANGED"),
    }[shape]
    if re.fullmatch(r"foundation-r-cdc-e2e-[0-9]+-[0-9]+", prefix) is None:
        raise ReadbackError("合成topicのprefixが不正です")
    where = (
        f"WHERE kafka_topic='{prefix}.cdc_generic_fixture.{route}' "
        f"AND kafka_partition=0 AND kafka_offset={offset}"
    )
    for suffix, expected in (
        ("raw_cdc.delivery_history", 1),
        ("bronze_cdc.change_events", 0),
        ("quarantine_cdc.invalid_events", 1),
    ):
        reason_filter = (
            f" AND reason_code='{reason}'"
            if suffix.startswith("quarantine")
            else ""
        )
        rows = trino.query(
            f"SELECT count(*) FROM lake.{namespace}_{suffix} "
            f"{where}{reason_filter}"
        )
        require(rows, [[expected]], "異常世代の原本・隔離・Bronze分離")


def assert_routing_divergence(
    trino: Trino, namespace: str, prefix: str
) -> None:
    """CREATE VIEW後に経路が分岐しても、当該キーを返さない。"""
    source = Source(
        prefix, "cdc_generic_fixture", "fresh", "meters", ("meter_id",), True
    )
    sandbox = f"{namespace}_routing_fixture"
    copied = f"lake.{sandbox}.change_events"
    view = f"lake.{sandbox}.{source.view_prefix}_current_v"
    filter_rows = (
        "WHERE source_table='meters' AND operation='r' "
        "AND json_extract_scalar(after_json, '$.meter_id') IN ('101', '102')"
    )
    trino.query(f"CREATE SCHEMA lake.{sandbox}")
    trino.query(
        f"CREATE TABLE {copied} AS SELECT * "
        f"FROM lake.{namespace}_bronze_cdc.change_events {filter_rows}"
    )
    trino.query(
        current_sql(
            source,
            (("meter_id", "INTEGER"),),
            bronze_schema=sandbox,
            silver_schema=sandbox,
        )
    )
    query = f"SELECT meter_id FROM {view} ORDER BY meter_id"
    require(trino.query(query), [[101], [102]], "分岐前の全キー")
    names = [row[0] for row in trino.query(f"DESCRIBE {copied}")]
    if (
        not names
        or "kafka_partition" not in names
        or any(not re.fullmatch(r"[a-z][a-z_0-9]*", name) for name in names)
    ):
        raise ReadbackError("合成複製に必要な列がありません")
    projection = ", ".join(
        "kafka_partition + 1" if col == "kafka_partition" else col
        for col in names
    )
    trino.query(
        f"INSERT INTO {copied} SELECT {projection} FROM {copied} "
        "WHERE json_extract_scalar(after_json, '$.meter_id')='101'"
    )
    require(
        trino.query(verify_key_routing_sql(source, bronze_schema=sandbox)),
        [[1]],
        "別partitionに分岐したキーの診断",
    )
    require(trino.query(query), [[102]], "分岐キーは既存ビューでも遮断")


def assert_physical_nullable(
    trino: Trino, namespace: str, deadline: float
) -> None:
    """旧captureで新規レコードは届くが新しい物理列は含まれない。"""
    wait_for(
        trino,
        "SELECT operation, json_extract_scalar(after_json, '$.label'), "
        "json_extract(after_json, '$.physical_nullable_note') IS NULL "
        f"FROM lake.{namespace}_bronze_cdc.change_events "
        "WHERE source_table='meters' AND "
        "json_extract_scalar(after_json, '$.meter_id')='104'",
        [["c", "Physical nullable check", True]],
        deadline,
        "既存captureの固定列とSQL ServerからのCDC継続",
    )


def assert_fixture_mutations(
    trino: Trino, namespace: str, evidence: Any, deadline: float
) -> None:
    """互換スキーマはBronze、非JSONは原本付き隔離に入ることを確認。"""
    evidence = json.loads(evidence.read(1024))
    changed = evidence["changed"]
    poison = evidence["poison"]
    if type(changed) is not int or type(poison) is not int or changed < 0:
        raise ReadbackError("合成追加イベントの位置が不正です")
    if poison != changed + 1:
        raise ReadbackError("合成追加イベントが連続していません")
    bronze = f"lake.{namespace}_bronze_cdc.change_events"
    wait_for(
        trino,
        "SELECT json_extract_scalar(after_json, '$.phase2_nullable_note'), "
        "json_extract_scalar(before_json, '$.phase2_nullable_note') IS NULL, "
        f"commit_lsn > (SELECT max(commit_lsn) FROM {bronze} "
        "WHERE source_table='channels' AND kafka_partition=0 "
        f"AND kafka_offset < {changed}) "
        f"FROM {bronze} "
        "WHERE source_table='channels' AND kafka_partition=0 "
        f"AND kafka_offset={changed}",
        [["合成通知", True, True]],
        deadline,
        "互換nullable追加と単調なLSNがBronzeへ保存されること",
    )
    wait_for(
        trino,
        f"SELECT count(*) FROM lake.{namespace}_quarantine_cdc.invalid_events "
        "WHERE ends_with(kafka_topic, '.channels') AND kafka_partition=0 "
        f"AND kafka_offset={poison} AND length(reason_code) > 0 "
        "AND length(value_bytes) > 0",
        [[1]],
        deadline,
        "不正JSONが原本付きで隔離されること",
    )
    require(
        trino.query(
            f"SELECT count(*) FROM lake.{namespace}_bronze_cdc.change_events "
            "WHERE source_table='channels' AND kafka_partition=0 "
            f"AND kafka_offset={poison}"
        ),
        [[0]],
        "poisonがBronzeへ混入しないこと",
    )


def assert_raw_parity(
    trino: Trino, namespace: str, evidence: Any, deadline: float
) -> None:
    """独立Kafka読取りのハッシュとIceberg原本を座標ごとに比較する。"""
    expected = json.loads(evidence.read(1024 * 1024))
    if not expected:
        raise ReadbackError("Kafka原本証跡が空です")
    wait_for(
        trino,
        "SELECT kafka_topic, kafka_partition, kafka_offset, "
        "lower(to_hex(sha256(key_bytes))), "
        "lower(to_hex(sha256(value_bytes))) "
        f"FROM lake.{namespace}_raw_cdc.delivery_history "
        "ORDER BY kafka_topic, kafka_partition, kafka_offset",
        expected,
        deadline,
        "KafkaとRawの原本バイト一致、過不足・重複なし",
    )


def main() -> int:
    """対象段階を1つだけ検証する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    endpoints = parser.add_mutually_exclusive_group(required=True)
    endpoints.add_argument("--endpoint")
    endpoints.add_argument("--isolated-network", action="store_true")
    parser.add_argument("--logical-server", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument(
        "phase",
        choices=(
            "snapshot",
            "ready",
            "stream",
            "expanded",
            "mutations",
            "nullable-anchor",
            "physical-nullable",
            "routing-divergence",
            "bad-marker",
            "raw-parity",
            "boundary-rows",
            "unique-event-ids",
        ),
    )
    parser.add_argument("--broker-evidence", type=argparse.FileType("r"))
    parser.add_argument("--offset", type=int)
    parser.add_argument(
        "--fault",
        choices=("raw", "bronze", "before", "after", "outage", "restored"),
    )
    parser.add_argument("--marker", choices=("missing", "wrong"))
    args = parser.parse_args()
    namespace_shape = r"generic_e2e_[0-9]{1,14}_[0-9]{1,14}"
    if re.fullmatch(namespace_shape, args.namespace) is None:
        parser.error("合成CDC専用のnamespaceが必要です")
    trino = Trino(
        _INTERNAL_ENDPOINT if args.isolated_network else args.endpoint,
        isolated_network=args.isolated_network,
    )
    deadline = time.monotonic() + 240
    if args.phase == "ready":
        wait_for(
            trino,
            "SELECT 1",
            [[1]],
            time.monotonic() + 90,
            "Trinoの独立SQL疎通",
        )
    elif args.phase == "unique-event-ids":
        assert_unique_event_ids(trino, args.namespace)
    elif args.phase == "snapshot":
        assert_snapshot(trino, args.logical_server, args.namespace, deadline)
    elif args.phase == "stream":
        assert_stream(trino, args.logical_server, args.namespace, deadline)
    elif args.phase == "expanded":
        assert_expanded(trino, args.namespace, args.logical_server, deadline)
    elif args.phase == "bad-marker":
        if args.marker is None or args.offset is None or args.offset < 0:
            parser.error("合成世代の種別とoffsetが必須です")
        assert_bad_marker(
            trino,
            args.namespace,
            args.logical_server,
            args.offset,
            args.marker,
        )
    elif args.phase == "routing-divergence":
        assert_routing_divergence(trino, args.namespace, args.logical_server)
    elif args.phase == "physical-nullable":
        assert_physical_nullable(trino, args.namespace, deadline)
    elif args.phase == "nullable-anchor":
        wait_for(
            trino,
            "SELECT count(*) "
            f"FROM lake.{args.namespace}_bronze_cdc.change_events "
            "WHERE source_table='channels' AND operation='u' "
            "AND json_extract_scalar(after_json, '$.label')='Nullable anchor'",
            [[1]],
            deadline,
            "nullable発行の直前に実UPDATEが保存されたこと",
        )
    elif args.phase == "mutations" and args.broker_evidence:
        assert_fixture_mutations(
            trino, args.namespace, args.broker_evidence, deadline
        )
    elif args.phase == "boundary-rows":
        if args.fault is None or args.offset is None:
            parser.error("offset・故障段階が必須です")
        if args.offset < 0:
            parser.error("offsetは0以上です")
        assert_boundary_rows(trino, args.namespace, args.offset, args.fault)
    elif args.phase == "raw-parity" and args.broker_evidence:
        assert_raw_parity(
            trino, args.namespace, args.broker_evidence, deadline
        )
    else:
        parser.error("Kafka原本のハッシュ証跡が必要です")
    print(f"GENERIC_CDC_CHECK_SUCCESS phase={args.phase}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
