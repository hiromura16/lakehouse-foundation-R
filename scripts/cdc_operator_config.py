"""CDC用設定ルートの非秘密参照を一度だけ型付きで解決する。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .cdc_config_layout import Layout
    from .cdc_table_config import read_config_bytes
else:
    from cdc_config_layout import Layout
    from cdc_table_config import read_config_bytes

_FILE_CAP = 16 * 1024
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}")


class OperatorConfigError(ValueError):
    """設定原文、内部パス、資格情報を含まない診断。"""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise OperatorConfigError("CDC_OPERATOR_CONFIG_DUPLICATE_KEY")
        result[key] = value
    return result


def _path_ref(root, value):
    """正本の下にある明示参照だけを解決する。cwdは基準にしない。"""
    if not isinstance(value, str):
        raise OperatorConfigError("CDC_OPERATOR_CONFIG_PATH_INVALID")
    entries = value.split("/")
    if not 1 <= len(entries) <= 8 or not all(
        _COMPONENT.fullmatch(entry) for entry in entries
    ):
        raise OperatorConfigError("CDC_OPERATOR_CONFIG_PATH_INVALID")
    return root.joinpath(*entries)


@dataclass(frozen=True)
class OperatorConfig:
    """ファイル位置と非秘密の正本ハッシュ。"""

    env_file: Path
    table_config: Path
    namespace_config: Path
    sha256: str


def parse_operator_config(layout: Layout, data: bytes) -> OperatorConfig:
    """厳格な version 1 と三つの非秘密参照を受け入れる。"""
    if not data or len(data) > _FILE_CAP:
        raise OperatorConfigError("CDC_OPERATOR_CONFIG_SIZE_INVALID")
    try:
        config = json.loads(data, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise OperatorConfigError("CDC_OPERATOR_CONFIG_JSON_INVALID") from None
    if (
        type(config) is not dict
        or set(config) != {"version", "runtime", "source", "kafka"}
        or type(config["version"]) is not int
        or config["version"] != 1
    ):
        raise OperatorConfigError("CDC_OPERATOR_CONFIG_SHAPE_INVALID")

    def path(section, key):
        row = config[section]
        if type(row) is not dict or set(row) != {key}:
            raise OperatorConfigError("CDC_OPERATOR_CONFIG_SHAPE_INVALID")
        return _path_ref(layout.config, row[key])

    return OperatorConfig(
        env_file=path("runtime", "env_file"),
        table_config=path("source", "table_config"),
        namespace_config=path("kafka", "namespace_config"),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def load_operator_config(layout: Layout) -> OperatorConfig:
    """ファイル境界を検証してから非秘密の設定参照を読む。"""
    data = read_config_bytes(
        layout.main_config,
        max_bytes=_FILE_CAP,
        error_factory=OperatorConfigError,
        code_prefix="CDC_OPERATOR_CONFIG",
        private_root=layout.config,
    )
    return parse_operator_config(layout, data)
