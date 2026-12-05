"""管理APIへのループバック接続を初期設定と日常点検で共有する。"""

import base64
import json
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from native.http_client import NoRedirect

DASHBOARDS = Path(__file__).with_name("dashboards")
DASHBOARD = DASHBOARDS / "applications.json"
HOST_VMS = DASHBOARDS / "host-vms.json"


def local_api(directory, port):
    """生成済みの設定からループバック専用のAPIクライアントを作る。"""
    if not 1 <= port <= 65535:
        raise ValueError("ポート番号が範囲外です。")
    with (directory / "tools.env").open(encoding="utf-8") as stream:
        env = dict(
            line.strip().split("=", 1) for line in stream if "=" in line
        )
    user, password = env["TOOLS_OBSERVE_USER"], env["TOOLS_OBSERVE_PASSWORD"]
    raw = f"{user}:{password}".encode()
    authorization = "Basic " + base64.b64encode(raw).decode()
    opener = build_opener(ProxyHandler({}), NoRedirect)

    def request(path, body=None):
        """管理者の認証情報をファイルや標準出力へ追加せずに送る。"""
        headers = {
            "Authorization": authorization,
            "Content-Type": "application/json",
        }
        data = None if body is None else json.dumps(body).encode()
        address = f"http://127.0.0.1:{port}/api/default{path}"
        with opener.open(Request(address, data, headers), timeout=15) as reply:
            return json.load(reply)

    return request
