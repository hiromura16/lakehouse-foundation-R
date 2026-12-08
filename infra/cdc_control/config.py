"""CDC専用DB設定と、実行時だけ秘密を読み込む接続生成。"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import ip_network
from pathlib import Path
from typing import Any

from infra.cdc_control.model import IDENTIFIER, ControlError, bounded, checked

RESERVED = {"lakekeeper", "postgres", "template0", "template1", "public"}


def namespace_identifier(value: str) -> str:
    """既存DBとの境界を明示し、安全な未衝突の名前に限定する。"""
    checked(value, IDENTIFIER)
    if value in RESERVED or value.startswith("pg_"):
        raise ValueError("CONTROL_RESERVED_IDENTIFIER")
    return value


@dataclass(frozen=True, slots=True)
class ControlNames:
    """専用DBと権限を分ける3つのロール名。"""

    database: str = "foundation_r_cdc_control"
    migrator: str = "foundation_r_cdc_control_migrator"
    app: str = "foundation_r_cdc_control_app"
    reader: str = "foundation_r_cdc_control_reader"
    diagnostics_subnet: str | None = None

    def __post_init__(self) -> None:
        """予約名、データベースとロールの名前衝突は拒否する。"""
        names = (self.database, *self.roles)
        for value in names:
            namespace_identifier(value)
        if len(set(names)) != len(names):
            raise ValueError("CONTROL_IDENTIFIERS_COLLIDE")
        if self.diagnostics_subnet is not None:
            try:
                cidr = ip_network(self.diagnostics_subnet, strict=True)
            except ValueError:
                raise ValueError(
                    "CONTROL_DIAGNOSTICS_SUBNET_INVALID"
                ) from None
            private = (
                ip_network("10.0.0.0/8"),
                ip_network("172.16.0.0/12"),
                ip_network("192.168.0.0/16"),
                ip_network("fd00::/8"),
            )
            if (
                cidr.with_prefixlen != self.diagnostics_subnet
                or cidr.num_addresses < 4
                or not any(
                    cidr.version == segment.version and cidr.subnet_of(segment)
                    for segment in private
                )
            ):
                raise ValueError("CONTROL_DIAGNOSTICS_SUBNET_INVALID")

    @property
    def roles(self) -> tuple[str, str, str]:
        """一貫した順で、移行・実行・参照ロールを返す。"""
        return self.migrator, self.app, self.reader


def read_password(path: Path) -> str:
    """所有者だけが読める直下の通常ファイルを開く。"""
    if not path.is_absolute() or ".." in path.parts or path.name in ("", "."):
        raise ControlError("CONTROL_SECRET_PATH_INVALID")
    # ルートから各階層を開き、親もシンボリックリンクを追わない。
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = None
    try:
        fd = os.open("/", dir_flags)
        for part in path.parts[1:-1]:
            parent = os.open(part, dir_flags, dir_fd=fd)
            os.close(fd)
            fd = parent
            meta = os.fstat(fd)
            if meta.st_mode & 0o022 or meta.st_uid not in (0, os.geteuid()):
                raise ControlError("CONTROL_SECRET_PATH_INVALID")
        with os.fdopen(
            os.open(
                path.name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=fd,
            ),
            "rb",
        ) as handle:
            s = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(s.st_mode)
                or s.st_uid != os.geteuid()
                or stat.S_IMODE(s.st_mode) not in (0o400, 0o600)
                or not 1 <= s.st_size <= 4096
            ):
                raise ControlError("CONTROL_SECRET_FILE_INVALID")
            value = handle.read(4097).removesuffix(b"\n")
            if (
                not value
                or len(value) > 4096
                or any(c in value for c in (b"\x00", b"\r", b"\n"))
            ):
                raise ControlError("CONTROL_SECRET_FILE_INVALID")
            return value.decode("utf-8")
    except (OSError, UnicodeError):
        raise ControlError("CONTROL_SECRET_FILE_INVALID") from None
    finally:
        if fd is not None:
            os.close(fd)


@dataclass(frozen=True, slots=True)
class ControlSettings:
    """Consumer用の限定接続。公開設定にはパスワード値を入れない。"""

    host: str
    port: int
    database: str
    app_role: str
    password_file: Path
    sslmode: str = "disable"
    sslrootcert: Path | None = None

    def __post_init__(self) -> None:
        """非TLSは明示されたDocker内専用ホストだけに限る。"""
        namespace_identifier(self.database)
        namespace_identifier(self.app_role)
        bounded(self.port, 1)
        if (
            not isinstance(self.host, str)
            or not 1 <= len(self.host) <= 253
            or not all(
                c.isascii() and (c.isalnum() or c in ".-") for c in self.host
            )
            or self.port > 65535
            or not isinstance(self.password_file, Path)
            or not self.password_file.is_absolute()
        ):
            raise ValueError("CONTROL_CONNECTION_SETTING_INVALID")
        if self.sslmode == "disable":
            if self.host != "catalog-db" or self.sslrootcert is not None:
                raise ValueError("CONTROL_CONNECTION_SETTING_INVALID")
        elif (
            self.sslmode != "verify-full"
            or not isinstance(self.sslrootcert, Path)
            or not self.sslrootcert.is_absolute()
        ):
            raise ValueError("CONTROL_CONNECTION_SETTING_INVALID")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> ControlSettings:
        """許可したキーだけ読込み、偽の既定資格情報へフォールバックしない。"""
        required = {"host", "port", "database", "app_role", "password_file"}
        if (
            not isinstance(data, Mapping)
            or not required.issubset(data)
            or set(data) - required - {"sslmode", "sslrootcert"}
        ):
            raise ValueError("CONTROL_CONNECTION_SETTING_INVALID")
        values = dict(data)
        for name in ("password_file", "sslrootcert"):
            if name in values and values[name] is not None:
                if not isinstance(values[name], str):
                    raise ValueError("CONTROL_CONNECTION_SETTING_INVALID")
                values[name] = Path(values[name])
        try:
            return cls(**values)
        except TypeError:
            raise ValueError("CONTROL_CONNECTION_SETTING_INVALID") from None

    def connect(self) -> Any:
        """新規接続を返し、ドライバー由来の秘密・接続情報は出さない。"""
        try:
            import psycopg

            options = {
                "host": self.host,
                "port": self.port,
                "dbname": self.database,
                "user": self.app_role,
                "password": read_password(self.password_file),
                "sslmode": self.sslmode,
                "connect_timeout": 5,
                "application_name": "foundation-r-cdc-control",
                "options": "-c statement_timeout=15000 -c lock_timeout=5000",
            }
            if self.sslrootcert is not None:
                options["sslrootcert"] = str(self.sslrootcert)
            return psycopg.connect(**options)
        except ControlError:
            raise
        except Exception:
            raise ControlError("CONTROL_DB_CONNECT_FAILED") from None
