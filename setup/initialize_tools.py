"""運用ツールの資格情報を、新規の非公開ディレクトリに一度だけ生成する。"""

import argparse
import json
import secrets
import sys
from pathlib import Path

# スクリプトの直接実行でも共通ライブラリを読み込む。
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from native.private_files import create_private  # noqa: E402


def initialize(directory: Path) -> Path:
    """追加ツールごとの秘密を用意し、作成した tools.env のパスを返します。

    directory はチェックアウト外に置く新規フォルダーです。
    既存のフォルダーは再利用できるため、生成では上書きしません。
    """
    directory = directory.expanduser().absolute()
    if (
        directory.resolve().is_relative_to(ROOT)
        or any(path.is_symlink() for path in (directory, *directory.parents))
        or any(ch in str(directory) for ch in "\\'\n\r")
    ):
        raise ValueError("チェックアウト外の通常のパスを指定してください。")
    directory.mkdir(mode=0o700)
    values = {
        "TOOLS_OBSERVE_USER": "operator@example.invalid",
        "TOOLS_OBSERVE_PASSWORD": "Aa1!" + secrets.token_hex(24),
        "TOOLS_EXPLORER_KEY": secrets.token_hex(32),
        "TOOLS_INFLUX_TOKEN_FILE": f"'{directory / 'influx-admin.json'}'",
        "TOOLS_OBSERVE_PASSCODE_FILE": f"'{directory / 'observe-passcode'}'",
    }
    files = {
        "influx-admin.json": json.dumps(
            {"name": "_admin", "token": "apiv3_" + secrets.token_urlsafe(48)}
        ),
        "tools.env": "\n".join(
            f"{key}={value}" for key, value in values.items()
        ),
    }
    created = []
    try:
        for name, contents in files.items():
            path = directory / name
            create_private(path, contents)
            created.append(path)
    except OSError:
        for path in created:
            path.unlink()
        # 途中失敗した場所に再初期化をかける前に内容を確認できるよう残す。
        raise
    return directory / "tools.env"


def main():
    """初回の設定ファイルを生成し、保存先だけを表示する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory",
        type=Path,
        default=Path.home() / ".config/lakehouse-foundation-r/tools",
        help="新規作成する専用ディレクトリ。既存の設定は再利用してください。",
    )
    try:
        path = initialize(parser.parse_args().directory)
    except (OSError, ValueError) as error:
        parser.exit(1, f"追加ツールの設定を作成できません。{error}\n")
    print(f"設定ファイルを作成しました。{path}")


if __name__ == "__main__":
    main()
