"""ホストされた使い捨てE2Eの名前空間とTrinoカタログを生成する。"""

from __future__ import annotations

import argparse
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

_SAFE_PART = re.compile(r"[0-9]{1,14}")
_ACCESS = re.compile(r"[a-f0-9]{20}")
_SECRET = re.compile(r"[a-f0-9]{48}")
_WAREHOUSE = re.compile(r"[a-z][a-z0-9_-]{0,62}")


@dataclass(frozen=True)
class Stage:
    """単一のGitHub Actions試行の識別子。"""

    root: Path
    project: str
    namespace: str
    topic_prefix: str

    def create(self) -> Path:
        """既存データを上書きせず、0700で設定領域を作る。"""
        self.root.mkdir(mode=0o700)
        catalog_dir = self.root / "trino-catalog"
        catalog_dir.mkdir(mode=0o700)
        return catalog_dir


def from_hosted(env: Mapping[str, str]) -> Stage:
    """共有ランナーやローカル実行を制御境界で拒否する。"""
    if (
        env.get("GITHUB_ACTIONS") != "true"
        or env.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise ValueError("このE2E設定はGitHubホストランナー専用です")
    run = env.get("GITHUB_RUN_ID", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "")
    if not _SAFE_PART.fullmatch(run) or not _SAFE_PART.fullmatch(attempt):
        raise ValueError("実行ID／試行番号が不正です")
    root = Path(env.get("RUNNER_TEMP", ""))
    if not root.is_absolute() or len(root.parts) < 3:
        raise ValueError("ランナーの専用一時パスが必要です")
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("一時パスは実体ディレクトリに限定します")
    suffix = f"{int(run)}_{int(attempt)}"
    if len(suffix) < 6:
        raise ValueError("合成実行IDが短すぎます")
    project = f"generic-cdc-e2e-{run}-{attempt}"
    return Stage(
        root / project,
        project,
        f"generic_e2e_{suffix}",
        f"foundation-r-cdc-e2e-{run}-{attempt}",
    )


def write_trino_catalog(path: Path, env_path: Path, warehouse: str) -> None:
    """合成の環境ファイルから秘密を移し、出力には表示しない。"""
    if not _WAREHOUSE.fullmatch(warehouse):
        raise ValueError("warehouse識別子が不正です")
    fd = os.open(env_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 65536
        ):
            raise ValueError("合成設定は所有者だけが読めるファイルに限定")
        contents = stream.read(65537)
    keys = set()
    access = secret = ""
    for line in contents.splitlines():
        name, _, value = line.partition("=")
        if name not in {"S3_ACCESS_KEY", "S3_SECRET_KEY"}:
            continue
        if name in keys:
            raise ValueError("合成設定に重複したキーがあります")
        keys.add(name)
        if name == "S3_ACCESS_KEY":
            access = value.strip("\"'")
        else:
            secret = value.strip("\"'")
    if not _ACCESS.fullmatch(access) or not _SECRET.fullmatch(secret):
        raise ValueError("合成ストレージ設定の形式が想定と異なります")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(
            "connector.name=iceberg\n"
            "iceberg.catalog.type=rest\n"
            "iceberg.rest-catalog.uri=http://catalog:8181/catalog\n"
            f"iceberg.rest-catalog.warehouse={warehouse}\n"
            "iceberg.rest-catalog.view-endpoints-enabled=true\n"
            "fs.s3.enabled=true\n"
            "s3.endpoint=http://storage:8333\n"
            "s3.region=us-east-1\n"
            "s3.path-style-access=true\n"
            f"s3.aws-access-key={access}\n"
            f"s3.aws-secret-key={secret}\n"
        )


def main() -> int:
    """ステージを確保するか、合成カタログを作る。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "trino"))
    parser.add_argument("--warehouse")
    args = parser.parse_args()
    stage = from_hosted(os.environ)
    if args.action == "create":
        stage.create()
        print(f"GENERIC_CDC_PROJECT={stage.project}")
        print(f"GENERIC_CDC_STAGE={stage.root}")
        print(f"GENERIC_CDC_NAMESPACE={stage.namespace}")
        print(f"GENERIC_CDC_TOPIC_PREFIX={stage.topic_prefix}")
        print(f"GENERIC_CDC_TRINO_CATALOG_DIR={stage.root / 'trino-catalog'}")
    elif args.warehouse:
        write_trino_catalog(
            stage.root / "trino-catalog" / "lake.properties",
            stage.root / "site.env",
            args.warehouse,
        )
    else:
        parser.error("合成warehouse識別子が必要です")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
