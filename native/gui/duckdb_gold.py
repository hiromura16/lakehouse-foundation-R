"""承認済みの日次生産だけをメモリ内で定型集計する。"""

import re
from datetime import date
from decimal import Decimal

MAX_ROWS = 200
TABLES = {
    "files": "gold.factory_daily_production",
    "sql": "sql_gold.factory_daily_production",
    "cdc": "cdc_gold.factory_daily_production",
}
QUERY_LABELS = {
    "production": "工場別の生産量・歩留まり",
    "quality": "工場別の不良数・不良率",
}
PRODUCTION = """
    SELECT factory_id, count(*) AS production_days,
           sum(planned_qty) AS planned_qty, sum(good_qty) AS good_qty,
           sum(total_qty) AS total_qty,
           round(100.0 * sum(good_qty) / nullif(sum(total_qty), 0), 2)
               AS yield_pct
    FROM approved_gold GROUP BY factory_id HAVING count(*) >= ?
    ORDER BY factory_id
"""
QUALITY = """
    SELECT factory_id, count(*) AS production_days,
           sum(reject_qty) AS reject_qty, sum(total_qty) AS total_qty,
           round(100.0 * sum(reject_qty) / nullif(sum(total_qty), 0), 2)
               AS reject_pct
    FROM approved_gold GROUP BY factory_id HAVING count(*) >= ?
    ORDER BY reject_qty DESC, factory_id
"""
QUERIES = {"production": PRODUCTION, "quality": QUALITY}
QUANTITIES = ("planned_qty", "good_qty", "reject_qty", "total_qty")


class PartialGold(ValueError):
    """APIが上限で省略したデータを定型集計に渡さない。"""


def _quantity(value):
    """JSONの整数かDECIMAL文字列を精度を保ったまま受け取る。"""
    if type(value) is int or (
        isinstance(value, str) and re.fullmatch(r"[0-9]{1,38}", value)
    ):
        number = int(value)
        if 0 <= number < 10**38:
            return Decimal(number)
    raise ValueError("公開済みGoldの数量が不正です。")


def _rows(data, channel, release):
    """経路・公開世代・件数と工場日キーを照合する。"""
    if (
        channel not in TABLES
        or not isinstance(release, str)
        or not re.fullmatch(r"[0-9]{1,20}", release)
        or data.get("release_snapshot_id") != release
        or data.get("table") != TABLES[channel]
    ):
        raise ValueError("集計のデータ出所または公開世代が一致しません。")
    rows, total = data.get("rows"), data.get("total_rows")
    if (
        not isinstance(rows, list)
        or type(total) is not int
        or not 0 <= len(rows) <= min(total, MAX_ROWS)
    ):
        raise ValueError("公開済みGoldの件数が不正です。")
    if len(rows) != total:
        raise PartialGold("該当する全行が揃っていません。")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("公開済みGoldの行が不正です。")
        factory = row.get("factory_id")
        stamp = row.get("production_date")
        if (
            not isinstance(factory, str)
            or not re.fullmatch(r"[^\s\x00-\x1f]{1,128}", factory)
            or not isinstance(stamp, str)
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", stamp)
        ):
            raise ValueError("公開済みGoldの工場または日付が不正です。")
        day = date.fromisoformat(stamp)
        if (factory, day) in seen:
            raise ValueError("公開済みGoldに重複キーがあります。")
        seen.add((factory, day))
        quantities = {key: _quantity(row.get(key)) for key in QUANTITIES}
        if int(quantities["good_qty"]) + int(quantities["reject_qty"]) != int(
            quantities["total_qty"]
        ):
            raise ValueError("公開済みGoldの総生産数が一致しません。")
        yield {"factory_id": factory, "production_date": day, **quantities}


def connect():
    """ファイル・ネット接続も拡張機能も使わない独立したメモリ接続。"""
    import duckdb

    return duckdb.connect(
        ":memory:",
        config={
            "threads": "1",
            "memory_limit": "128MB",
            "max_temp_directory_size": "0B",
            "enable_external_access": "false",
            "allow_unsigned_extensions": "false",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
        },
    )


def summarize(data, *, channel, release, query, minimum_days):
    """用意されたSELECTだけで、固定した公開世代の全該当行を集計する。"""
    if not isinstance(query, str) or query not in QUERIES:
        raise ValueError("未定義の集計です。")
    if type(minimum_days) is not int or minimum_days not in (1, 3, 7):
        raise ValueError("未定義の最小稼働日数です。")
    rows = list(_rows(data, channel, release))
    if not rows:
        return []
    import pyarrow as pa

    schema = pa.schema(
        [
            ("factory_id", pa.string()),
            ("production_date", pa.date32()),
            *((key, pa.decimal128(38, 0)) for key in QUANTITIES),
        ]
    )
    with connect() as db:
        db.register("approved_gold", pa.Table.from_pylist(rows, schema))
        cursor = db.execute(QUERIES[query], [minimum_days])
        columns = [field[0] for field in cursor.description]
        return [
            dict(zip(columns, row, strict=True)) for row in cursor.fetchall()
        ]
