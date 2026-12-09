"""指定したCDCソースのTrino SilverビューSQLを生成する。

業務列の解釈は表示側の契約とし、収集対象の設定には追加しない。
このモジュールはSQLを実行しない。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

_SCALAR_TYPES = frozenset(
    {"BOOLEAN", "INTEGER", "BIGINT", "DOUBLE", "VARCHAR", "DATE", "JSON"}
)
_DECIMAL = re.compile(r"DECIMAL\(([1-9][0-9]?),([0-9]{1,2})\)")
_RESERVED = frozenset(
    {
        "event_id",
        "operation",
        "schema_version",
        "kafka_offset",
        "primary_key_json",
        "after_json",
        "before_json",
    }
)


def _checked(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("空文字または制御文字を含む名前は指定できません")
    return value


def _identifier(value: str) -> str:
    return '"' + _checked(value).replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + _checked(value).replace("'", "''") + "'"


def _qualified(*parts: str) -> str:
    return ".".join(map(_identifier, parts))


def _sql_type(value: str) -> str:
    if value in _SCALAR_TYPES:
        return value
    match = _DECIMAL.fullmatch(value)
    if match:
        precision, scale = map(int, match.groups())
        if 0 <= scale <= precision <= 38:
            return f"DECIMAL({precision},{scale})"
    raise ValueError("型変換に許可されていないTrino型です")


@dataclass(frozen=True)
class Source:
    """1つの明示的なDDL登録元を表す。"""

    logical_server: str
    database: str
    schema: str
    table: str
    primary_key: tuple[str, ...]
    current_state: bool

    def __post_init__(self) -> None:
        for name in self.identity + self.primary_key:
            _checked(name)
        if len(set(self.primary_key)) != len(self.primary_key):
            raise ValueError("主キー列を重複指定できません")
        if self.current_state and not self.primary_key:
            raise ValueError("主キーのない表にCurrent Stateは作れません")

    @property
    def identity(self) -> tuple[str, str, str, str]:
        """論理サーバーを含むビューのソースを返す。"""
        return self.logical_server, self.database, self.schema, self.table

    @property
    def view_prefix(self) -> str:
        """区切りや大小文字で名前が衝突しない識別子を返す。"""
        stem = "_".join(
            re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "source"
            for name in self.identity[1:]
        )[:64]
        encoded = json.dumps(self.identity, ensure_ascii=False).encode()
        return f"{stem}_{hashlib.sha256(encoded).hexdigest()[:16]}"


def _source_filter(source: Source) -> str:
    columns = (
        "source_logical_server",
        "source_database",
        "source_schema",
        "source_table",
    )
    return "\n  AND ".join(
        f"{name} = {_literal(value)}"
        for name, value in zip(columns, source.identity, strict=True)
    )


def _expressions(
    fields: tuple[tuple[str, str], ...], json_field: str
) -> list[str]:
    if json_field not in {"after_json", "before_json"}:
        raise ValueError("JSON列はbeforeまたはafterに限定します")
    aliases: set[str] = set()
    expressions = []
    for name, data_type in fields:
        alias = _checked(name).lower()
        if alias in aliases or alias in _RESERVED:
            raise ValueError("型付け列の名前が重複しています")
        aliases.add(alias)
        element = (
            f"element_at(CAST(json_parse({json_field}) AS map(varchar, json)),"
            f" {_literal(name)})"
        )
        sql_type = _sql_type(data_type)
        expression = (
            element
            if sql_type == "JSON"
            else f"CAST(json_extract_scalar({element}, '$') AS {sql_type})"
        )
        expressions.append(expression)
    return expressions


def history_sql(
    source: Source,
    fields: tuple[tuple[str, str], ...],
    catalog: str = "lake",
    bronze_schema: str = "bronze_cdc",
    silver_schema: str = "silver_cdc",
) -> str:
    """必要な表に限り、型付きの変更履歴ビューを生成する。"""
    view = _qualified(catalog, silver_schema, source.view_prefix + "_history")
    bronze = _qualified(catalog, bronze_schema, "change_events")
    # 削除にもbeforeを残し、型情報だけを公開側で決める。
    projections = []
    if fields:
        types = ", ".join(
            f"{_identifier(name)} {_sql_type(data_type)}"
            for name, data_type in fields
        )
        for json_field, alias in (
            ("before_json", "before_row"),
            ("after_json", "after_row"),
        ):
            args = ", ".join(_expressions(fields, json_field))
            projections.append(f"CAST(ROW({args}) AS ROW({types})) AS {alias}")
    projection = "".join(f",\n       {item}" for item in projections)
    return f"""CREATE VIEW {view} AS
SELECT event_id, operation, schema_version, kafka_offset,
       before_json, after_json{projection}
FROM {bronze}
WHERE {_source_filter(source)}
  AND operation IN ('r', 'c', 'u', 'd')"""


def current_sql(
    source: Source,
    fields: tuple[tuple[str, str], ...] = (),
    catalog: str = "lake",
    bronze_schema: str = "bronze_cdc",
    silver_schema: str = "silver_cdc",
) -> str:
    """最新イベントを選んでから業務削除を除外するSQLを返す。"""
    if not source.current_state or not source.primary_key:
        raise ValueError("対象ソースにはCurrent Stateを作れません")
    view = _qualified(
        catalog, silver_schema, source.view_prefix + "_current_v"
    )
    bronze = _qualified(catalog, bronze_schema, "change_events")
    projections = (
        f"{expr} AS {_identifier(name)}"
        for expr, (name, _) in zip(
            _expressions(fields, "after_json"), fields, strict=True
        )
    )
    projection = "".join(f",\n       {item}" for item in projections)
    return f"""CREATE VIEW {view} AS
WITH clean AS (
    SELECT primary_key_json
    FROM {bronze}
    WHERE {_source_filter(source)}
      AND operation IN ('r', 'c', 'u', 'd')
      AND primary_key_json IS NOT NULL
    GROUP BY primary_key_json
    -- 異なる配送経路に分岐したキーは、ビューを読み取るたびに除外する。
    HAVING count(DISTINCT ROW(
        kafka_cluster_id, kafka_topic_id, kafka_partition
    )) = 1
), ranked AS (
    SELECT event_id, operation, schema_version, kafka_offset,
           primary_key_json, after_json,
           row_number() OVER (
               PARTITION BY primary_key_json
               ORDER BY commit_lsn DESC NULLS LAST,
                        change_lsn DESC NULLS LAST,
                        event_serial_no DESC NULLS LAST,
                        kafka_partition DESC, kafka_offset DESC,
                        event_id DESC
           ) AS source_rank
    FROM {bronze}
    WHERE {_source_filter(source)}
      AND operation IN ('r', 'c', 'u', 'd')
      AND primary_key_json IN (SELECT primary_key_json FROM clean)
)
SELECT event_id, operation, schema_version, kafka_offset,
       primary_key_json, after_json{projection}
FROM ranked
WHERE source_rank = 1 AND operation <> 'd'"""


def verify_key_routing_sql(
    source: Source, catalog: str = "lake", bronze_schema: str = "bronze_cdc"
) -> str:
    """最新状態の前提外（同一キーが別履歴へ分岐）を数える。"""
    bronze = _qualified(catalog, bronze_schema, "change_events")
    return f"""SELECT count(*) FROM (
    SELECT primary_key_json
    FROM {bronze}
    WHERE {_source_filter(source)}
      AND operation IN ('r', 'c', 'u', 'd')
      AND primary_key_json IS NOT NULL
    GROUP BY primary_key_json
    HAVING count(DISTINCT ROW(
        kafka_cluster_id, kafka_topic_id, kafka_partition
    )) > 1
) AS split_keys"""
