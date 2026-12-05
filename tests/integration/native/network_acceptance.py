"""追加ツールの構成と、読み取りゲートのHTTP境界を確認する。"""

import argparse
import json
import subprocess
from pathlib import Path

from acceptance import load_test_env

# トークンは引数に渡さず、ヘッダーが必要な検査だけで読み取る。
PROBE = r"""
IFS= read -r reader
probe() {
    path=$1
    shift
    wget -Y off -S -O /dev/null "$@" "http://127.0.0.1:8080$path" 2>&1 |
        awk '$1 ~ /^HTTP\// { print $2; exit }'
}
probe /_gateway-health
probe /health
probe /v1/data-products
probe /v1/data-products --header="Authorization: Bearer $reader"
probe /run --post-data=''
probe /probe
"""


def output(*command, payload=None):
    """出力を検査用に受け取り、設定やトークンはログへ出さない。"""
    return subprocess.run(
        command,
        input=payload,
        text=True,
        capture_output=True,
        check=True,
        timeout=40,
    ).stdout


def validate(compose, reader):
    """n8nを除去した構成で、許可した読取経路だけが応答することを確認する。"""
    model = json.loads(output(*compose, "config", "--format", "json"))
    assert model["services"].keys().isdisjoint({"n8n", "tools-db"})
    assert (
        model["networks"]
        .keys()
        .isdisjoint({"automation_apps", "automation_db"})
    )
    actual = output(
        *compose,
        "exec",
        "-T",
        "read-api",
        "sh",
        "-c",
        PROBE,
        payload=reader + "\n",
    ).splitlines()
    assert actual == ["204", "200", "401", "200", "405", "404"], actual
    print("読み取りゲートの認証・操作の拒否と、追加ツール構成を確認しました。")


def main():
    """稼働済みの合成環境で受入検査を実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--tools", type=Path, required=True)
    parser.add_argument("--ipam", type=Path)
    parser.add_argument("--sudo", action="store_true")
    args = parser.parse_args()
    docker = ["sudo", "-n", "docker"] if args.sudo else ["docker"]
    compose = [
        *docker,
        "compose",
        "-p",
        args.project,
        "--env-file",
        str(args.site),
        "--env-file",
        str(args.tools),
        "-f",
        "compose.yaml",
        "-f",
        "deploy/operations/compose.gui.yaml",
        "-f",
        "deploy/operations/compose.tools.yaml",
    ]
    if args.ipam is not None:
        compose.extend(("-f", str(args.ipam)))
    validate(compose, load_test_env(args.site)["READER_TOKEN"])


if __name__ == "__main__":
    main()
