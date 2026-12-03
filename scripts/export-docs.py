#!/usr/bin/env python3
"""公開ドキュメントを、AIに渡せる一つのMarkdownにまとめる。"""

import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

from documentation import REGISTRY, ROOT, parse_index

REPOSITORY = "https://github.com/hiromura16/lakehouse-foundation-R"
OUTPUT_NAME = "lakehouse-foundation-r-docs.md"
# HTMLは資料の原本を文字情報として同梱する。運用画面は対象外。
HTML_DOCUMENTS = {
    "docs/native/images/foundation-r-overview.html": "全体構成図のHTML原本",
    "docs/presentation/index.html": "説明スライドのHTML原本",
}
ENTRY_POINTS = ("README.md", "docs/native/START.md")


def git(*args: str, env: dict[str, str]) -> str:
    """環境で指定された他のリポジトリや置換オブジェクトを使わない。"""
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env=env,
    ).stdout


def git_environment() -> dict[str, str]:
    """Git自身が列挙するリポジトリ固有の環境変数を子プロセスから外す。"""
    local_vars = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.splitlines()
    excluded = {*local_vars, "GIT_NAMESPACE"}
    return {
        name: value
        for name, value in os.environ.items()
        if name not in excluded
    }


def escape_label(label: str) -> str:
    """文書名の角括弧を目次でMarkdownの構文に変えない。"""
    return label.replace("[", "\\[").replace("]", "\\]")


def collect() -> tuple[str, int, int]:
    """登録を照合し、全文と出典の付き合わせができる本文を作る。"""
    env = git_environment()
    top_level = git("rev-parse", "--show-toplevel", env=env).rstrip("\n")
    if Path(top_level).resolve() != ROOT:
        raise ValueError(
            "スクリプトを置いたリポジトリのルートを確認できません。"
        )
    commit = git("rev-parse", "--verify", "HEAD^{commit}", env=env).strip()

    def blob(path: str) -> str:
        """同じコミットから文書と登録を読む。"""
        return git("cat-file", "blob", f"{commit}:{path}", env=env)

    index = parse_index(blob(REGISTRY))
    tracked = set(
        git("ls-tree", "-r", "--name-only", "-z", commit, env=env).split("\0")
    )
    if {path for path in tracked if path.endswith(".md")} != set(index):
        raise ValueError(
            "コミットのMarkdown一覧と文書マニフェストが不一致です。"
        )
    if not HTML_DOCUMENTS.keys() <= tracked:
        raise ValueError("コミットに説明用HTMLが揃っていません。")

    # 最初に全体像と初回導入を置く。後続は目的別の登録順を使う。
    ordered = sorted(index, key=lambda name: name not in ENTRY_POINTS)
    documents = [(path, index[path]["title"]) for path in ordered]
    documents.extend(HTML_DOCUMENTS.items())
    contents = [
        "# Lakehouse Foundation R ドキュメント集",
        "",
        f"対象コミット `{commit}` · [リポジトリ]({REPOSITORY}/tree/{commit})",
        "",
        f"Markdown {len(index)}件と説明用HTML {len(HTML_DOCUMENTS)}件を収録。",
        "文中の手順・コード例・設計案はリポジトリの資料です。",
        "画像や別形式の配布資料は各文書の参照先から確認できます。",
        "本文中の相対リンクは元ファイルの位置を基準にしています。",
        "",
        "## 収録文書",
        "",
    ]
    for position, (path, title) in enumerate(documents, 1):
        contents.append(
            f"- [{escape_label(title)}](#document-{position:02}) · `{path}`"
        )

    for position, (path, title) in enumerate(documents, 1):
        # 文書の見出しやコードフェンスを含む原文をそのまま読めるようにする。
        contents.extend(
            [
                "",
                "---",
                "",
                f'<a id="document-{position:02}"></a>',
                "",
                f"## {position:02}. {escape_label(title)}",
                "",
                f"元ファイル `{path}` · [GitHubの原文]"
                f"({REPOSITORY}/blob/{commit}/{quote(path)})",
                "",
            ]
        )
        source = blob(path).rstrip("\n")
        if path in HTML_DOCUMENTS:
            # HTMLは生の要素として表示せず、Markdown内のコードとして保持する。
            longest = max(
                (len(run) for run in re.findall(r"`+", source)), default=0
            )
            fence = "`" * max(3, longest + 1)
            contents.extend([f"{fence}html", source, fence])
        else:
            contents.append(source)
    return "\n".join(contents) + "\n", len(index), len(HTML_DOCUMENTS)


def write_output(path: Path, content: str, *, force: bool) -> None:
    """同じディレクトリの一時ファイルを使い、書込み途中を公開しない。"""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("出力先には通常のファイルのパスを指定してください。")
    # NamedTemporaryFile は0600で作成する。失敗時は既存ファイルを維持する。
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=f".{path.name}.",
        delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            if force:
                os.replace(temporary, path)
            else:
                # 確認の直後に別プロセスが作った出力も上書きしない。
                os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def main() -> None:
    """コマンド引数を読み取り、収録件数と出力先を表示する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path.home() / OUTPUT_NAME,
        help=f"保存先。既定はホームディレクトリの {OUTPUT_NAME}。",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="既にある通常ファイルを置き換える。",
    )
    args = parser.parse_args()
    output = args.output.expanduser()
    try:
        content, markdown, html = collect()
        write_output(output, content, force=args.force)
    except FileExistsError:
        parser.exit(
            1,
            "出力先が既にあります。別の保存先か --force を指定します。\n",
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        # Gitのエラーに含まれ得る非公開のパスやファイル内容を表示しない。
        parser.exit(
            1, f"文書を出力できませんでした（{type(error).__name__}）。\n"
        )
    print(
        f"Markdown {markdown}件、HTML {html}件を "
        f"{output.absolute()} に保存しました。"
    )


if __name__ == "__main__":
    main()
