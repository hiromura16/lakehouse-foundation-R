"""CDC の監視対象を、外部 JSON から安全に解決する。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 1024 * 1024
MAX_TABLES = 1024
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


class TableConfigError(ValueError):
    """設定値やパスを明かさずに診断コードを返す。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TableSelection:
    """SQL Server スキーマとテーブルの組、および監視の有効状態。"""

    schema: str
    table: str
    enabled: bool

    @property
    def qualified_name(self) -> str:
        """Debezium が照合するスキーマ付きのテーブル名を返す。"""
        return f"{self.schema}.{self.table}"


@dataclass(frozen=True)
class TableConfig:
    """検証・整列済みの監視対象と、原本照合用のハッシュ。"""

    database: str
    tables: tuple[TableSelection, ...]
    sha256: str

    @property
    def configured_tables(self) -> tuple[str, ...]:
        """無効行も含む、設定済みのテーブル名を返す。"""
        return tuple(row.qualified_name for row in self.tables)

    @property
    def enabled_tables(self) -> tuple[str, ...]:
        """実際に監視するテーブル名を返す。"""
        return tuple(row.qualified_name for row in self.tables if row.enabled)

    @property
    def table_include_list(self) -> str:
        """Debezium の正規表現に各テーブルをリテラルとして渡す。"""
        # ドットをエスケープし、別スキーマの表への意図しない一致を防ぐ。
        return ",".join(re.escape(name) for name in self.enabled_tables)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """後勝ちで設定が変わらないように重複キーを拒否する。"""
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise TableConfigError("TABLE_CONFIG_DUPLICATE_KEY")
        values[key] = value
    return values


def _identifier(value: object, code: str) -> str:
    """安全な通常識別子の部分集合だけを受け付ける。"""
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise TableConfigError(code)
    return value


def parse_table_config(data: bytes) -> TableConfig:
    """UTF-8 JSON を検証し、入力順によらない型付き設定を返す。"""
    if len(data) > MAX_CONFIG_BYTES:
        raise TableConfigError("TABLE_CONFIG_TOO_LARGE")
    try:
        values = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise TableConfigError("TABLE_CONFIG_INVALID_JSON") from None
    # int の桁上限を超える JSON も原文を含めずに報告する。
    except ValueError as error:
        if isinstance(error, TableConfigError):
            raise
        raise TableConfigError("TABLE_CONFIG_INVALID_JSON") from None
    if not isinstance(values, dict) or values.keys() != {
        "version",
        "database",
        "tables",
    }:
        raise TableConfigError("TABLE_CONFIG_INVALID_KEYS")
    if (
        type(values["version"]) is not int
        or values["version"] != SCHEMA_VERSION
    ):
        raise TableConfigError("TABLE_CONFIG_UNSUPPORTED_VERSION")
    database = _identifier(values["database"], "TABLE_CONFIG_INVALID_DATABASE")
    rows = values["tables"]
    if not isinstance(rows, list) or len(rows) > MAX_TABLES:
        raise TableConfigError("TABLE_CONFIG_INVALID_TABLES")

    seen: set[tuple[str, str]] = set()
    tables: list[TableSelection] = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {
            "schema",
            "table",
            "enabled",
        }:
            raise TableConfigError("TABLE_CONFIG_INVALID_TABLE_KEYS")
        schema = _identifier(row["schema"], "TABLE_CONFIG_INVALID_SCHEMA")
        table = _identifier(row["table"], "TABLE_CONFIG_INVALID_TABLE")
        enabled = row["enabled"]
        if type(enabled) is not bool:
            raise TableConfigError("TABLE_CONFIG_INVALID_ENABLED")
        # 大文字小文字を区別しない照合順序でも同一表が二重登録されない。
        identity = schema.lower(), table.lower()
        if identity in seen:
            raise TableConfigError("TABLE_CONFIG_DUPLICATE_TABLE")
        seen.add(identity)
        tables.append(TableSelection(schema, table, enabled))

    if not any(row.enabled for row in tables):
        raise TableConfigError("TABLE_CONFIG_NO_ENABLED_TABLES")
    tables.sort(key=lambda row: (row.schema.lower(), row.table.lower()))
    return TableConfig(
        database, tuple(tables), hashlib.sha256(data).hexdigest()
    )


def _open_config(path: Path) -> int:
    """Linux 上で全階層の symlink を拒否し、設定の記述子を開く。"""
    if not path.is_absolute() or ".." in path.parts or not path.name:
        raise TableConfigError("TABLE_CONFIG_PATH_INVALID")

    # resolve/lstat 後にパスを開き直さず、検証中のリンク差し替えも防ぐ。
    dir_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    directory = os.open(path.anchor, dir_flags)
    try:
        for part in path.parts[1:-1]:
            next_directory = os.open(part, dir_flags, dir_fd=directory)
            os.close(directory)
            directory = next_directory
        # FIFO 等で fstat より前に読み込みが止まることを避ける。
        return os.open(
            path.name,
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
            dir_fd=directory,
        )
    finally:
        os.close(directory)


def load_table_config(path: Path) -> TableConfig:
    """絶対パスの通常ファイルから、サイズ上限付きで設定を読む。"""
    try:
        descriptor = _open_config(Path(path))
        try:
            attributes = os.fstat(descriptor)
            if not stat.S_ISREG(attributes.st_mode):
                raise TableConfigError("TABLE_CONFIG_NOT_REGULAR")
            if attributes.st_size > MAX_CONFIG_BYTES:
                raise TableConfigError("TABLE_CONFIG_TOO_LARGE")
            # サイズが増えても、上限までのバイトしか読み込まない。
            data = bytearray()
            while len(data) <= MAX_CONFIG_BYTES:
                remaining = MAX_CONFIG_BYTES + 1 - len(data)
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                data.extend(chunk)
            return parse_table_config(bytes(data))
        finally:
            os.close(descriptor)
    except OSError:
        raise TableConfigError("TABLE_CONFIG_UNREADABLE") from None
