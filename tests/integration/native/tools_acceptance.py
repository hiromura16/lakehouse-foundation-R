"""PoC運用ツールの入口と、許可された疎通先の応答を確認する。"""

import argparse
import json
from pathlib import Path
from urllib.request import urlopen

from monitoring.openobserve.client import DASHBOARD, local_api

HEALTH_TARGETS = (
    "lakehouse",
    "grafana",
    "prometheus",
    "catalog",
    "browser",
    "openobserve",
    "explorer",
    "influxdb",
)


def verify_observe_board(directory, port):
    """登録済み4パネルの実配置とアプリ別の凡例・単位を照合する。"""
    config = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    request = local_api(directory, port)
    matches = [
        item
        for item in request("/dashboards")["dashboards"]
        if item["title"] == config["title"]
    ]
    assert len(matches) == 1, "標準ボードが一意に登録されていません。"
    dashboard_id = matches[0]["dashboard_id"]
    board = request(f"/dashboards/{dashboard_id}")["v8"]
    (tab,) = board["tabs"]
    panels = tab["panels"]
    assert [panel["id"] for panel in panels] == [
        panel["id"] for panel in config["tabs"][0]["panels"]
    ]
    assert [
        tuple(panel["layout"][key] for key in ("x", "y", "w", "h"))
        for panel in panels
    ] == [(0, 0, 96, 20), (96, 0, 96, 20), (0, 20, 96, 20), (96, 20, 96, 20)]
    assert [panel["queries"][0]["query"] for panel in panels[:2]] == [
        "min by (app) (probe_success)",
        "1000 * max by (app) (probe_duration_seconds)",
    ]
    assert [
        panel["queries"][0]["config"]["promql_legend"] for panel in panels[:2]
    ] == ["{app}", "{app}"]
    print("OpenObserveの192列、アプリ別の凡例、ミリ秒換算を確認しました。")


def verify(port):
    """ポータル・Explorerの表示と8つの固定疎通先を確認する。"""
    for offset in (0, 3):
        with urlopen(
            f"http://127.0.0.1:{port + offset}/", timeout=10
        ) as reply:
            assert reply.status == 200
            assert reply.headers.get("WWW-Authenticate") is None
    origin = f"http://127.0.0.1:{port}"
    for target in HEALTH_TARGETS:
        with urlopen(f"{origin}/status/{target}", timeout=10) as response:
            assert response.status == 200, target
    with urlopen(origin + "/services.json", timeout=10) as reply:
        inventory = json.load(reply)
    assert set(row["id"] for row in inventory) == set(HEALTH_TARGETS)
    assert all(
        row["path"] is None
        for row in inventory
        if row["id"] in {"catalog", "prometheus"}
    )
    with urlopen(origin + "/status.js", timeout=10) as reply:
        assert "readHealth" in reply.read().decode()
    for path in ("/", "/slides/"):
        with urlopen(origin + path, timeout=10) as reply:
            assert "Foundation R" in reply.read().decode(), path
    print("運用ツールの画面、固定の8疎通先、説明資料を確認しました。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, default=18506)
    args = parser.parse_args()
    verify(args.port)
    verify_observe_board(args.directory, args.port + 2)
