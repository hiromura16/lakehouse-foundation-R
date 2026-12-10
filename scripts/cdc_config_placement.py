"""CDC 設定ディレクトリの初期化と読み取り専用の配置監査。"""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

if __package__:
    from .cdc_config_layout import Layout
else:
    from cdc_config_layout import Layout

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_MAX_AUDIT_PATHS = 1024
_CONFIG_DIRS = (
    "sources",
    "tables",
    "profiles",
    "conf.d",
    "secrets",
    "secrets/sqlserver",
    "secrets/kafka",
    "secrets/tls",
    "secrets/control-db",
)
_SAMPLE_TABLES = (
    b'{\n  "schema_version": 1,\n  "source": {"database": "factory"},\n'
    b'  "tables": [\n'
    b'    {"schema": "dbo", "table": "sample_records", "enabled": true,\n'
    b'     "primary_key": ["id"], "current_state": true,\n'
    b'     "capture_generation": "capture-' + b"a" * 64 + b'"}\n' + b"  ]\n}\n"
)
PlacementKind = Literal[
    "config",
    "secret",
    "state",
    "receipt",
    "export",
    "backup",
    "log",
    "lock",
    "runtime",
    "cache",
]


class ConfigPlacementError(ValueError):
    """入力されたパスや値を出力しない CDC 配置の診断。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AuditCandidate:
    """利用者が明示した移行元・分類・推奨先（読み取り専用）。"""

    kind: PlacementKind
    source: Path
    suggested: Path


def _safe_path(value: Path) -> Path:
    """絶対・非ルートの Linux パスだけを、探索せずに受理する。"""
    try:
        path = Path(value)
        encoded = os.fsencode(path)
        if (
            path.anchor == "/"
            and path.name
            and ".." not in path.parts
            and b"\0" not in encoded
            and len(encoded) <= 4095
            and all(len(part) <= 255 for part in encoded.split(b"/"))
        ):
            return path
    except (TypeError, UnicodeError):
        pass
    raise ConfigPlacementError("CDC_PLACEMENT_INVALID_PATH")


def _metadata(parent: int, name: str) -> os.stat_result | None:
    """リンクを辿らず通常ファイル・ディレクトリだけを記録する。"""
    try:
        found = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not (stat.S_ISREG(found.st_mode) or stat.S_ISDIR(found.st_mode)):
        raise ConfigPlacementError("CDC_PLACEMENT_UNSAFE_PATH")
    return found


def _private_dir(attributes: os.stat_result) -> None:
    """別の利用者やグループに開かれた設定先は使わない。"""
    if (
        attributes.st_uid != os.geteuid()
        or stat.S_IMODE(attributes.st_mode) != 0o700
    ):
        raise ConfigPlacementError("CDC_PLACEMENT_UNSAFE_DIRECTORY")


def _trusted_ancestor(attributes: os.stat_result) -> None:
    """書換可能な一般共用ディレクトリを経由して作成しない。"""
    privileged_owner = attributes.st_uid in {0, os.geteuid()}
    shared_write = bool(attributes.st_mode & 0o022)
    root_sticky = attributes.st_uid == 0 and bool(
        attributes.st_mode & stat.S_ISVTX
    )
    if not privileged_owner or (shared_write and not root_sticky):
        raise ConfigPlacementError("CDC_PLACEMENT_UNSAFE_DIRECTORY")


def _inside_checkout(directory: int) -> bool:
    """Git 作業ツリーの中へ設定ファイルを生成しない。"""
    try:
        os.stat(".git", dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _directory(path: Path, *, created: list[str] | None = None) -> int:
    """全階層を記述子で辿り、後から同じパス名を開き直さない。"""
    path = _safe_path(path)
    fd = os.open("/", _DIRECTORY_FLAGS)
    traversed = Path("/")
    try:
        for part in path.parts[1:]:
            traversed /= part
            if created is not None:
                _trusted_ancestor(os.fstat(fd))
                if _inside_checkout(fd):
                    raise ConfigPlacementError("CDC_PLACEMENT_INSIDE_CHECKOUT")
            try:
                adjacent = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if created is None:
                    raise
                try:
                    # 既存ディレクトリは chmod しない。
                    os.mkdir(part, 0o700, dir_fd=fd)
                    created.append(str(traversed))
                except FileExistsError:
                    pass
                adjacent = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = adjacent
        if created is not None:
            if _inside_checkout(fd):
                raise ConfigPlacementError("CDC_PLACEMENT_INSIDE_CHECKOUT")
            _private_dir(os.fstat(fd))
        return fd
    except BaseException:
        os.close(fd)
        raise


def _child_dir(
    parent: int, parts: tuple[str, ...], *, create: bool = True
) -> tuple[int, bool]:
    """初期化の許可リストにあるディレクトリだけを安全に作る。"""
    directory = os.dup(parent)
    try:
        created = False
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=directory)
                    created = True
                except FileExistsError:
                    created = False
            adjacent = os.open(part, _DIRECTORY_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = adjacent
            _private_dir(os.fstat(directory))
            if _inside_checkout(directory):
                raise ConfigPlacementError("CDC_PLACEMENT_INSIDE_CHECKOUT")
        return directory, created
    except BaseException:
        os.close(directory)
        raise


def _existing_template(attributes: os.stat_result | None) -> bool:
    """既存の正規ファイルは内容を読まずに、そのまま維持する。"""
    if attributes is None:
        return False
    if (
        not stat.S_ISREG(attributes.st_mode)
        or attributes.st_uid != os.geteuid()
        or attributes.st_mode & 0o022
    ):
        raise ConfigPlacementError("CDC_PLACEMENT_UNSAFE_TEMPLATE")
    return True


def _create_template(parent: int, name: str, content: bytes) -> bool:
    """新規テンプレートを完成してから、上書きせず公開する。"""
    if _existing_template(_metadata(parent, name)):
        return False
    scratch = ".init-" + secrets.token_hex(16)
    descriptor = os.open(
        scratch,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=parent,
    )
    try:
        try:
            pending = memoryview(content)
            while pending:
                written = os.write(descriptor, pending)
                if written <= 0:
                    raise ConfigPlacementError("CDC_PLACEMENT_WRITE_FAILED")
                pending = pending[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            # link は宛先が既にあれば失敗し、上書きしない。
            os.link(
                scratch,
                name,
                src_dir_fd=parent,
                dst_dir_fd=parent,
                follow_symlinks=False,
            )
        except FileExistsError:
            if not _existing_template(_metadata(parent, name)):
                raise ConfigPlacementError("CDC_PLACEMENT_UNSAFE_TEMPLATE")
            return False
        return True
    finally:
        os.unlink(scratch, dir_fd=parent)


def _preflight_templates(root: int) -> None:
    """既存の場所に危険な経路やファイルがあれば作成前に止める。"""
    for relative in _CONFIG_DIRS:
        try:
            directory, _ = _child_dir(root, Path(relative).parts, create=False)
        except FileNotFoundError:
            continue
        try:
            if relative == "tables":
                _existing_template(_metadata(directory, "default.json"))
        finally:
            os.close(directory)


def init_config(layout: Layout, *, profile: str = "local-poc") -> dict:
    """標準設定先の安全なディレクトリと、既知のサンプルだけを作る。"""
    if profile != "local-poc":
        raise ConfigPlacementError("CDC_PLACEMENT_INVALID_PROFILE")
    root = _safe_path(layout.config)
    created_paths: list[str] = []
    kept_templates: list[str] = []
    try:
        fd = _directory(root, created=created_paths)
        try:
            _preflight_templates(fd)
            for relative in _CONFIG_DIRS:
                child, made = _child_dir(fd, Path(relative).parts)
                os.close(child)
                if made:
                    created_paths.append(str(root / relative))
            tables, _ = _child_dir(fd, ("tables",))
            try:
                target = str(root / "tables" / "default.json")
                if _create_template(tables, "default.json", _SAMPLE_TABLES):
                    created_paths.append(target)
                else:
                    kept_templates.append(target)
            finally:
                os.close(tables)
        finally:
            os.close(fd)
    except OSError:
        raise ConfigPlacementError(
            "CDC_PLACEMENT_INITIALIZATION_FAILED"
        ) from None
    return {
        "profile": profile,
        "config_root": str(root),
        "created_paths": created_paths,
        "kept_templates": kept_templates,
        "next_files": [str(root / "tables" / "default.json")],
    }


def _kind_root(layout: Layout, kind: PlacementKind) -> Path:
    """監査の推奨先を、種別ごとの標準ルートへ限定する。"""
    roots = {
        "config": layout.config,
        "secret": layout.secrets,
        "state": layout.data / "state",
        "receipt": layout.receipts,
        "export": layout.data / "exports",
        "backup": layout.data / "backups",
        "log": layout.state / "logs",
        "lock": layout.state / "locks",
        "runtime": layout.runtime,
        "cache": layout.cache,
    }
    if kind not in roots:
        raise ConfigPlacementError("CDC_PLACEMENT_INVALID_KIND")
    return _safe_path(roots[kind])


def _read_metadata(path: Path) -> os.stat_result | None:
    """対象は開かず、存在とリンクではないことだけを確認する。"""
    try:
        if path.parent == Path("/"):
            parent = os.open("/", _DIRECTORY_FLAGS)
        else:
            parent = _directory(path.parent)
    except FileNotFoundError:
        return None
    try:
        return _metadata(parent, path.name)
    finally:
        os.close(parent)


def audit_paths(
    layout: Layout,
    candidates: Iterable[AuditCandidate],
    *,
    git_tracked: Iterable[Path] | None = None,
) -> dict:
    """現在の配置をメタデータだけで比較し、何も書き換えない。"""
    tracked = None
    if git_tracked is not None:
        tracked = {_safe_path(path) for path in git_tracked}
    checked: list[tuple[PlacementKind, Path, Path]] = []
    sources: set[Path] = set()
    destination_count: dict[Path, int] = {}
    for item in candidates:
        if len(checked) >= _MAX_AUDIT_PATHS:
            raise ConfigPlacementError("CDC_PLACEMENT_TOO_MANY_PATHS")
        source = _safe_path(item.source)
        suggested = _safe_path(item.suggested)
        target_root = _kind_root(layout, item.kind)
        if not suggested.is_relative_to(target_root) or (
            item.kind == "config" and suggested.is_relative_to(layout.secrets)
        ):
            raise ConfigPlacementError("CDC_PLACEMENT_OUTSIDE_STANDARD_ROOT")
        if source in sources:
            raise ConfigPlacementError("CDC_PLACEMENT_DUPLICATE_SOURCE")
        sources.add(source)
        checked.append((item.kind, source, suggested))
        destination_count[suggested] = destination_count.get(suggested, 0) + 1

    records = []
    try:
        for kind, source, suggested in sorted(checked):
            old = _read_metadata(source)
            target = old if source == suggested else _read_metadata(suggested)
            records.append(
                {
                    "kind": kind,
                    "source": str(source),
                    "suggested": str(suggested),
                    "exists": old is not None,
                    "uid": old.st_uid if old is not None else None,
                    "gid": old.st_gid if old is not None else None,
                    "mode": (
                        format(stat.S_IMODE(old.st_mode), "04o")
                        if old is not None
                        else None
                    ),
                    # 実ファイルは読まないため、旧 env/ログ等も保守的に扱う。
                    "may_contain_secret": kind
                    in {"config", "secret", "backup", "runtime", "log"},
                    "git_tracked": None
                    if tracked is None
                    else source in tracked,
                    "collision": destination_count[suggested] > 1
                    or (source != suggested and target is not None),
                    "already_in_place": source == suggested
                    and old is not None,
                }
            )
    except OSError:
        raise ConfigPlacementError("CDC_PLACEMENT_UNSAFE_PATH") from None
    return {"dry_run": True, "paths": records}
