"""実ソースと合成素材で共通の形式検査とファイル公開。"""

import csv
import io
import json
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "medallion/sources.json"


def contracts():
    """リポジトリに記録した6ソースの列とファイル名の契約を読み込む。"""
    return json.loads(CONTRACT.read_text())["sources"]


def encoded_sources(data):
    """元の文字列の値を変換せず、CSVまたはJSON Linesに直列化する。"""
    result = {}
    for source in contracts():
        rows = data[source["table"]]
        if source["path"].endswith(".csv"):
            stream = io.StringIO(newline="")
            writer = csv.DictWriter(
                stream, fieldnames=source["columns"], lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)
            payload = stream.getvalue().encode("utf-8")
        else:
            payload = "".join(
                json.dumps(row, ensure_ascii=False, separators=(",", ":"))
                + "\n"
                for row in rows
            ).encode("utf-8")
        result[source["path"]] = payload
    return result


def output_directory(path):
    """外部の出力先を、その内容に手を加えずに検証する。"""
    path = Path(path).expanduser().absolute()
    if path.resolve().is_relative_to(ROOT):
        raise ValueError(
            "The output directory must be outside the source repository."
        )
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Output paths must not use symlinks.")
    if path.exists() and not path.is_dir():
        raise ValueError("Output must be a directory.")
    for part in ["csv", "json"]:
        child = path / part
        if child.is_symlink() or (child.exists() and not child.is_dir()):
            raise ValueError(
                "Source subdirectories must be ordinary directories."
            )
    return path


def publish_file(path, payload, replace=False):
    """完成したファイルを不可分に公開し、意図しない上書きを拒否する。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(path.name + "." + secrets.token_hex(6) + ".part")
    try:
        with staging.open("xb") as stream:
            stream.write(payload)
        if replace:
            os.replace(staging, path)
        else:
            os.link(staging, path)
    finally:
        staging.unlink(missing_ok=True)
