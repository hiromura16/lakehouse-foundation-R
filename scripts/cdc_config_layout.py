"""CDC 設定・状態・証跡を分離するためのパス解決。"""

from dataclasses import dataclass
from pathlib import Path


class PathLayoutError(ValueError):
    """パスやホスト名を含めない設定配置エラー。"""


def absolute_path(value):
    """相対パス、親参照、現在ディレクトリからの探索を許可しない。"""
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise PathLayoutError("CDC_LAYOUT_ABSOLUTE_PATH_REQUIRED")
    return path


def _optional_root(environment, name, fallback):
    """明示された無効な値は既定パスに黙って戻さない。"""
    value = environment.get(name)
    return absolute_path(value if value else fallback)


@dataclass(frozen=True)
class Layout:
    """実行時に一度だけ解決し、後続操作へ渡す標準配置。"""

    config: Path
    data: Path
    state: Path
    cache: Path
    runtime: Path

    @property
    def secrets(self):
        """秘密ファイル専用ルート。値へのアクセスはここで行わない。"""
        return self.config / "secrets"

    @property
    def main_config(self):
        """秘密値を保持しない主設定の位置。"""
        return self.config / "config.json"

    @property
    def tables(self):
        """既定の外部テーブル選択ファイルの位置。"""
        return self.config / "tables" / "default.json"

    @property
    def receipts(self):
        """実行の証跡は設定ツリーに書き戻さない。"""
        return self.data / "receipts"


def resolve_layout(*, home, uid, environment, config_root=None):
    """CLI、専用環境変数、XDG の順でルートを選ぶ。"""
    home = absolute_path(home)
    if type(uid) is not int or uid < 0:
        raise PathLayoutError("CDC_LAYOUT_UID_INVALID")
    suffix = Path("foundation-r/cdc")
    if config_root is not None:
        config = absolute_path(config_root)
    elif environment.get("FOUNDATION_R_CDC_CONFIG_HOME"):
        config = absolute_path(environment["FOUNDATION_R_CDC_CONFIG_HOME"])
    else:
        config = (
            _optional_root(environment, "XDG_CONFIG_HOME", home / ".config")
            / suffix
        )
    return Layout(
        config=config,
        data=_optional_root(
            environment, "XDG_DATA_HOME", home / ".local/share"
        )
        / suffix,
        state=_optional_root(
            environment, "XDG_STATE_HOME", home / ".local/state"
        )
        / suffix,
        cache=_optional_root(environment, "XDG_CACHE_HOME", home / ".cache")
        / suffix,
        runtime=_optional_root(
            environment, "XDG_RUNTIME_DIR", Path("/run/user") / str(uid)
        )
        / suffix,
    )
