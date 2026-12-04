"""設定用の秘密ファイルを上書きせず保存する共通処理。"""

import os


def create_private(path, contents):
    """同名ディレクトリや既存ファイルを上書きせず、0600で保存する。"""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(contents + "\n")
