"""初回のOpenObserveへ監視ダッシュボードを登録します。"""

import argparse
import json
from pathlib import Path

from monitoring.openobserve.client import DASHBOARD, HOST_VMS, local_api
from native.private_files import create_private


def provision(directory, request, *, host_metrics=False):
    """転送用パスコードを初回だけ保存し、同名のダッシュボードを保つ。"""
    passcode_file = directory / "observe-passcode"
    if not passcode_file.exists():
        data = request("/passcode")["data"]
        passcode = data["passcode"]
        if not isinstance(passcode, str) or not passcode.strip():
            raise ValueError("取得したパスコードが空です。")
        create_private(passcode_file, passcode)
    titles = {board["title"] for board in request("/dashboards")["dashboards"]}
    templates = (DASHBOARD, HOST_VMS) if host_metrics else (DASHBOARD,)
    for template in templates:
        document = json.loads(template.read_text(encoding="utf-8"))
        if document["title"] not in titles:
            request("/dashboards", document)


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
        provision(args.directory, request, host_metrics=args.host_metrics)
        print("転送用の設定とダッシュボードを確認しました。")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(
            1,
            f"OpenObserveの初期設定に失敗しました（{type(error).__name__}）。\n",
        )


if __name__ == "__main__":
    main()
