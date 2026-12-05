"""OpenObserveが監視メトリクスを受信しているかを確認します。"""

import argparse
from pathlib import Path
from urllib.parse import urlencode

from monitoring.openobserve.client import local_api


def series_count(request, *, host_metrics=False):
    """受信側でアプリの疎通か、接続できたVMを数える。"""
    query = "host_vm_up == 1" if host_metrics else "probe_success"
    parameters = urlencode({"query": query})
    reply = request(f"/prometheus/api/v1/query?{parameters}")
    series = reply["data"]["result"]
    if reply["status"] != "success" or not series:
        raise ValueError("受信した監視メトリクスがありません。")
    return len(series)


def main():
    """画面には確認結果だけを表示します。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--directory",
        type=Path,
        required=True,
        help="初期設定で tools.env が生成されたフォルダー。",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=18508,
        help="OpenObserve のループバックポート。配備で変えた場合に指定。",
    )
    parser.add_argument(
        "--host-metrics",
        action="store_true",
        help="ホストVMの監視を対象にします。",
    )
    args = parser.parse_args()
    try:
        request = local_api(args.directory, args.port)
        count = series_count(request, host_metrics=args.host_metrics)
        print(f"監視メトリクスを{count}系列受信しました。")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(
            1,
            f"OpenObserveの受信確認に失敗しました（{type(error).__name__}）。\n",
        )


if __name__ == "__main__":
    main()
