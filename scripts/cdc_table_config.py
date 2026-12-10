"""CDC の監視対象を、外部 JSON から安全に解決する。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
MAX_PRIMARY_KEY_COLUMNS = 16
MAX_CONFIG_BYTES = 1024 * 1024
MAX_TABLES = 1024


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
    primary_key: tuple[str, ...]
    current_state: bool
    capture_generation: str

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
    def enabled_selections(self) -> tuple[TableSelection, ...]:
        """有効な表の型付き主キー契約を順序付きで返す。"""
        return tuple(row for row in self.tables if row.enabled)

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


def safe_sql_identifier(value: object) -> bool:
    """SQL Serverの名前を、そのまま安全に照合できる部分集合。"""
    # 名前を正規化すると別のソースを選ぶため、入力表記を維持する。
    # コンマ・ドットはDebeziumが集合/完全名の区切りに使う。
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or value != value.strip()
        or not (value[0].isalpha() or value[0] == "_")
    ):
        return False
    return all(
        char in "_- " or unicodedata.category(char)[0] in "LMN"
        for char in value
    )


def _identifier(value: object, code: str) -> str:
    """SQL名は置換せず、曖昧な区切りや制御文字だけを拒否する。"""
    if not isinstance(value, str) or not safe_sql_identifier(value):
        raise TableConfigError(code)
    return value


def _primary_key(value: object) -> tuple[str, ...]:
    """構成列にだけ名前を指定し、順序と大文字小文字を保持する。"""
    if not isinstance(value, list) or len(value) > MAX_PRIMARY_KEY_COLUMNS:
        raise TableConfigError("TABLE_CONFIG_INVALID_PRIMARY_KEY")
    seen = set()
    for name in value:
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= 128
            or not name.strip()
            or any(not char.isprintable() for char in name)
            or name.casefold() in seen
        ):
            raise TableConfigError("TABLE_CONFIG_INVALID_PRIMARY_KEY")
        seen.add(name.casefold())
    return tuple(value)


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
        "schema_version",
        "source",
        "tables",
    }:
        raise TableConfigError("TABLE_CONFIG_INVALID_KEYS")
    if (
        type(values["schema_version"]) is not int
        or values["schema_version"] != SCHEMA_VERSION
    ):
        raise TableConfigError("TABLE_CONFIG_UNSUPPORTED_VERSION")
    source = values["source"]
    if not isinstance(source, dict) or source.keys() != {"database"}:
        raise TableConfigError("TABLE_CONFIG_INVALID_SOURCE")
    database = _identifier(source["database"], "TABLE_CONFIG_INVALID_DATABASE")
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
            "primary_key",
            "current_state",
            "capture_generation",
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
        primary_key = _primary_key(row["primary_key"])
        current_state = row["current_state"]
        if type(current_state) is not bool:
            raise TableConfigError("TABLE_CONFIG_INVALID_CURRENT_STATE")
        if current_state and not primary_key:
            raise TableConfigError("TABLE_CONFIG_CURRENT_STATE_REQUIRES_KEY")
        generation = row["capture_generation"]
        if not isinstance(generation, str) or not re.fullmatch(
            r"capture-[0-9a-f]{64}", generation
        ):
            raise TableConfigError("TABLE_CONFIG_INVALID_CAPTURE_GENERATION")
        tables.append(
            TableSelection(
                schema, table, enabled, primary_key, current_state, generation
            )
        )

    if not any(row.enabled for row in tables):
        raise TableConfigError("TABLE_CONFIG_NO_ENABLED_TABLES")
    tables.sort(key=lambda row: (row.schema.lower(), row.table.lower()))
    return TableConfig(
        database, tuple(tables), hashlib.sha256(data).hexdigest()
    )


def _open_config(path: Path, private_root: Path | None = None) -> int:
    """Linux 上で全階層の symlink を拒否し、設定の記述子を開く。"""
    # resolve/lstat 後にパスを開き直さず、検証中のリンク差し替えも防ぐ。
    dir_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    directory = os.open(path.anchor, dir_flags)
    try:
        previous = Path("/")
        for part in (*path.parts[1:-1], None):
            if private_root is not None:
                metadata = os.fstat(directory)
                owner = os.geteuid()
                if previous.is_relative_to(private_root):
                    accepted = metadata.st_uid == owner and (
                        stat.S_IMODE(metadata.st_mode) == 0o700
                    )
                else:
                    sticky = metadata.st_uid == 0 and bool(
                        metadata.st_mode & stat.S_ISVTX
                    )
                    accepted = metadata.st_uid in {0, owner} and (
                        not metadata.st_mode & 0o022 or sticky
                    )
                if not accepted:
                    raise PermissionError
            if part is not None:
                next_directory = os.open(part, dir_flags, dir_fd=directory)
                os.close(directory)
                directory = next_directory
                previous /= part
        # FIFO 等で fstat より前に読み込みが止まることを避ける。
        return os.open(
            path.name,
            os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,
            dir_fd=directory,
        )
    finally:
        os.close(directory)


def _valid_config_path(path: Path) -> bool:
    """走査前に、絶対パスと Linux の名前長・経路長を確認する。"""
    if path.anchor != "/" or ".." in path.parts or not path.name:
        return False
    try:
        encoded = os.fsencode(path)
        return (
            b"\0" not in encoded
            and len(encoded) <= 4095
            and all(len(part) <= 255 for part in encoded.split(b"/"))
        )
    except UnicodeError:
        return False


def read_config_bytes(
    path: Path,
    *,
    max_bytes: int,
    error_factory: Callable[[str], ValueError],
    code_prefix: str,
    private_root: Path | None = None,
    owner_only: bool = False,
) -> bytes:
    """通常ファイルを上限付きで読み、呼び出し側の診断規則を使う。"""
    path = Path(path)
    if not _valid_config_path(path):
        raise error_factory(f"{code_prefix}_PATH_INVALID")
    if private_root is not None and (
        not _valid_config_path(private_root)
        or not path.parent.is_relative_to(private_root)
    ):
        raise error_factory(f"{code_prefix}_UNTRUSTED_ROOT")
    try:
        descriptor = _open_config(path, private_root)
        try:
            attributes = os.fstat(descriptor)
            if not stat.S_ISREG(attributes.st_mode):
                raise error_factory(f"{code_prefix}_NOT_REGULAR")
            if owner_only and (
                attributes.st_uid != os.geteuid()
                or stat.S_IMODE(attributes.st_mode) != 0o600
            ):
                raise error_factory(f"{code_prefix}_UNTRUSTED_FILE")
            if private_root is not None and (
                attributes.st_uid != os.geteuid()
                or bool(attributes.st_mode & 0o022)
            ):
                raise error_factory(f"{code_prefix}_UNTRUSTED_FILE")
            if attributes.st_size > max_bytes:
                raise error_factory(f"{code_prefix}_TOO_LARGE")
            # stat 後に拡張されても読み込み上限を越えない。
            data = bytearray()
            while len(data) <= max_bytes:
                remaining = max_bytes + 1 - len(data)
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                data.extend(chunk)
            if len(data) > max_bytes:
                raise error_factory(f"{code_prefix}_TOO_LARGE")
            return bytes(data)
        finally:
            os.close(descriptor)
    except OSError:
        raise error_factory(f"{code_prefix}_UNREADABLE") from None


def load_table_config(
    path: Path, *, private_root: Path | None = None
) -> TableConfig:
    """絶対パスの通常ファイルから、サイズ上限付きで設定を読む。"""
    return parse_table_config(
        read_config_bytes(
            path,
            max_bytes=MAX_CONFIG_BYTES,
            error_factory=TableConfigError,
            code_prefix="TABLE_CONFIG",
            private_root=private_root,
        )
    )
