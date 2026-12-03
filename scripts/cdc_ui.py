#!/usr/bin/env python3
"""Foundation R専用CDC UIの資格情報とComposeを管理する。"""

import argparse
import ipaddress
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path

if __package__:
    from .cdc_ui_scan import ScanRejected, validate_ingress_scan, validate_scan
else:
    from cdc_ui_scan import ScanRejected, validate_ingress_scan, validate_scan

REPOSITORY = Path(__file__).resolve().parents[1]
IMAGE_LOCK = REPOSITORY / "infra" / "cdc-ui" / "image.lock.json"
AUTH_FILE = "auth.properties"
USERNAME_KEY = "spring.security.user.name"
PASSWORD_KEY = "spring.security.user.password"


class ImageNotApproved(ValueError):
    """指定候補の安全検査が未承認であることを表す。"""


def private_path(path, directory):
    """所有者、型、アクセス権を確認し、リンクを拒否する。"""
    expected = 0o700 if directory else 0o600
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("資格情報のパスはシンボリックリンクにできません。")
    info = path.lstat()
    right_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not right_type(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != expected
        or (not directory and info.st_nlink != 1)
    ):
        raise ValueError("資格情報の所有者、型、または権限が不正です。")


def outside_git(directory):
    """誤ってGit管理下へ秘密値を書き込まないよう拒否する。"""
    if any(
        (parent / ".git").exists() or (parent / ".git").is_symlink()
        for parent in (directory, *directory.parents)
    ):
        raise ValueError("資格情報はGit作業ツリーの外に置いてください。")


def initialize(directory):
    """既存設定を置換せず、専用ディレクトリへ資格情報を生成する。"""
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError("資格情報のディレクトリは実体の絶対パスが必要です。")
    outside_git(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_path(directory, directory=True)
    credential = directory / AUTH_FILE
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(credential, flags, 0o600), "w") as out:
        out.write(f"{USERNAME_KEY}=operator\n")
        out.write(f"{PASSWORD_KEY}={secrets.token_urlsafe(36)}\n")


def extend_no_proxy(original):
    """大文字・小文字それぞれの既存値をそのまま保持して補う。"""
    values = {part.strip() for part in original.split(",")}
    missing = [
        value
        for value in ("localhost", "127.0.0.1", "stage3-broker", "cdc-ui")
        if value not in values
    ]
    return ",".join([part for part in [original, *missing] if part])


def compose_environment(directory, source):
    """秘密値を環境へ展開せず、パスと実行UIDだけを渡す。"""
    private_path(directory, directory=True)
    outside_git(directory)
    auth_path = directory / AUTH_FILE
    private_path(auth_path, directory=False)
    if auth_path.stat().st_size > 1024:
        raise ValueError("資格情報ファイルの形式が不正です。")
    credentials = auth_path.read_text(encoding="ascii")
    expected = (
        rf"{re.escape(USERNAME_KEY)}=[a-zA-Z0-9_.-]{{1,80}}\n"
        rf"{re.escape(PASSWORD_KEY)}=[a-zA-Z0-9_-]{{32,128}}\n?"
    )
    if not re.fullmatch(expected, credentials):
        raise ValueError("資格情報ファイルの形式が不正です。")
    uid = os.getuid()
    if uid == 0:
        raise ValueError("CDC UIは非rootユーザーで実行してください。")
    bind = str(
        ipaddress.IPv4Address(source.get("LAKEHOUSE_BIND_IP") or "127.0.0.1")
    )
    port = int(source.get("CDC_UI_PORT") or "18513")
    if not 1024 <= port <= 65535:
        raise ValueError("CDC_UI_PORTは1024〜65535を指定してください。")
    return {
        **source,
        "CDC_UI_UID": str(uid),
        "CDC_UI_GID": str(os.getgid()),
        "CDC_UI_AUTH_FILE": str(auth_path),
        "CDC_UI_NO_PROXY": extend_no_proxy(source.get("NO_PROXY", "")),
        "CDC_UI_NO_PROXY_LOWER": extend_no_proxy(source.get("no_proxy", "")),
        "LAKEHOUSE_BIND_IP": bind,
        "CDC_UI_PORT": str(port),
    }


def selected_image(
    action, *, scan_report=None, ingress_report=None, isolated_poc=False
):
    """固定候補を検査し、未承認のイメージでは起動させない。"""
    record = json.loads(IMAGE_LOCK.read_text(encoding="utf-8"))
    image = record["image"]
    if (
        not re.fullmatch(
            r"ghcr\.io/kafbat/kafka-ui:v[0-9]+\.[0-9]+\.[0-9]+"
            r"@sha256:[0-9a-f]{64}",
            image,
        )
        or record["platform"] != "linux/amd64"
    ):
        raise ValueError("イメージの固定情報が不正です。")
    if action == "up":
        if not isolated_poc or scan_report is None or ingress_report is None:
            raise ImageNotApproved("隔離PoCの明示と検査証跡が必要です。")
        try:
            reports = []
            for path in (scan_report, ingress_report):
                private_path(path, directory=False)
                if path.stat().st_size > 8 * 1024 * 1024:
                    raise ScanRejected(
                        "検査証跡のサイズが上限を超えています。"
                    )
                reports.append(json.loads(path.read_text(encoding="utf-8")))
            validate_scan(record, reports[0])
            validate_ingress_scan(reports[1])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ImageNotApproved(
                "イメージの検査証跡が不適合です。"
            ) from None
    return image


def main(argv=None):
    """専用プロジェクトの構成検査・起動・停止だけを実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("init", "check", "up", "ps", "stop")
    )
    parser.add_argument(
        "--directory",
        type=Path,
        default=Path.home() / ".config" / "lakehouse-foundation-r" / "cdc-ui",
    )
    parser.add_argument("--scan-report", type=Path)
    parser.add_argument("--ingress-scan-report", type=Path)
    parser.add_argument("--isolated-poc", action="store_true")
    options = parser.parse_args(argv)
    try:
        if options.action == "init":
            initialize(options.directory)
            print("CDC UI用の資格情報を作成しました。値は表示しません。")
            return 0
        environment = compose_environment(options.directory, os.environ)
        environment["CDC_UI_IMAGE"] = selected_image(
            options.action,
            scan_report=options.scan_report,
            ingress_report=options.ingress_scan_report,
            isolated_poc=options.isolated_poc,
        )
    except FileExistsError:
        parser.exit(2, "既存の資格情報は上書きしません。\n")
    except ImageNotApproved:
        parser.exit(
            2,
            "隔離PoCの指定と適合するイメージ検査証跡がないため起動しません。\n",
        )
    except (OSError, ValueError, KeyError, TypeError):
        # パスの内容や資格情報を端末・CIログに出さない。
        parser.exit(2, "CDC UIのローカル設定を確認してください。\n")
    actions = {
        "check": ["config", "--quiet"],
        "up": [
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "180",
            "cdc-ui-ingress",
        ],
        "ps": ["ps", "cdc-ui"],
        "stop": ["down"],
    }
    command = [
        "docker",
        "compose",
        "--project-name",
        "foundation-r-cdc-ui",
        "--env-file",
        "/dev/null",
        "-f",
        str(REPOSITORY / "compose.cdc.ui.yaml"),
    ]
    return subprocess.run(
        command + actions[options.action],
        env=environment,
        cwd=REPOSITORY,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
