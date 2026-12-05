#!/usr/bin/env python3
"""CDC の設定置き場を作成し、移行前にファイルの所在を調べます。"""

import argparse
import json
import os
import sys
from pathlib import Path

from scripts.cdc_config_layout import PathLayoutError, resolve_layout
from scripts.cdc_config_placement import (
    AuditCandidate,
    ConfigPlacementError,
    audit_paths,
    init_config,
)


def main():
    """初期導入CLIを実行し、機械可読な結果と終了コードを返します。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--config-root",
        type=Path,
        help="設定を置くフォルダーの絶対パス。未指定時はXDG設定を参照",
    )
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser(
        "init",
        help="専用フォルダーと合成サンプルを新規作成します",
    )
    audit = commands.add_parser(
        "audit",
        help="現状と推奨先を表示します。ファイルは移動しません",
    )
    for option, explanation in (
        ("env-file", "現在の環境設定ファイル"),
        ("table-config", "現在の対象表JSON"),
        ("topic-map", "現在のトピック対応表"),
        ("state-receipt", "現在のCDC状態証跡"),
        ("oci-receipt", "現在のイメージ証跡"),
        ("sql-properties", "SQL接続の資格情報のファイル"),
        ("truststore", "SQL証明書の信頼ストア"),
    ):
        audit.add_argument(
            "--" + option,
            type=Path,
            help=explanation + "の絶対パス。内容は読まずメタデータを確認",
        )
    args = parser.parse_args()
    try:
        layout = resolve_layout(
            home=Path.home(),
            uid=os.getuid(),
            environment=os.environ,
            config_root=args.config_root,
        )
        if args.operation == "init":
            result = init_config(layout)
        else:
            paths = (
                ("config", args.env_file, layout.config / "compose.env"),
                ("config", args.table_config, layout.tables),
                (
                    "state",
                    args.topic_map,
                    layout.data / "state/topics.json",
                ),
                (
                    "receipt",
                    args.state_receipt,
                    layout.receipts / "state.json",
                ),
                (
                    "receipt",
                    args.oci_receipt,
                    layout.receipts / "images.json",
                ),
                (
                    "secret",
                    args.sql_properties,
                    layout.secrets / "sqlserver/reader.properties",
                ),
                (
                    "secret",
                    args.truststore,
                    layout.secrets / "tls/sql-reader.p12",
                ),
            )
            result = audit_paths(
                layout,
                (
                    AuditCandidate(kind, current, suggested)
                    for kind, current, suggested in paths
                    if current is not None
                ),
            )
        print(json.dumps(result))
    except (ConfigPlacementError, PathLayoutError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
