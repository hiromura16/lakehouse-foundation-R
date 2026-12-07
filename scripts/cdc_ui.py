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
    from . import cdc_ui_scan
    from .cdc_namespace_config import DEFAULT_NAMESPACE, load_namespace_config
else:
    import cdc_ui_scan
    from cdc_namespace_config import DEFAULT_NAMESPACE, load_namespace_config

REPOSITORY = Path(__file__).resolve().parents[1]
IMAGE_LOCK = REPOSITORY / "infra" / "cdc-ui" / "image.lock.json"
AUTH_FILE = "auth.properties"
USERNAME_KEY = "spring.security.user.name"
PASSWORD_KEY = "spring.security.user.password"
INGRESS_CONFIG_TARGET = "/etc/nginx/nginx.conf"
METHOD_POLICY_TARGET = "/etc/nginx/cdc-ui-method-policy.conf"
UI_PROJECT = "foundation-r-cdc-ui"


def method_policy_path(*, read_only):
    """固定された入口ポリシーだけをComposeに渡す。"""
    name = "ingress-read-only.conf" if read_only else "ingress-operator.conf"
    return REPOSITORY / "infra" / "cdc-ui" / name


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


def extend_no_proxy(original, broker_alias=DEFAULT_NAMESPACE.broker_alias):
    """大文字・小文字それぞれの既存値をそのまま保持して補う。"""
    values = {part.strip() for part in original.split(",")}
    missing = [
        value
        for value in ("localhost", "127.0.0.1", broker_alias, "cdc-ui")
        if value not in values
    ]
    return ",".join([part for part in [original, *missing] if part])


def compose_environment(
    directory, source, namespace=DEFAULT_NAMESPACE, *, read_only=False
):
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
        "CDC_UI_READ_ONLY": "true" if read_only else "false",
        "CDC_UI_METHOD_POLICY_FILE": str(
            method_policy_path(read_only=read_only)
        ),
        "CDC_UI_BROKER_BOOTSTRAP": namespace.bootstrap,
        "CDC_UI_BROKER_NETWORK": namespace.resource_prefix + "_broker",
        "CDC_UI_NO_PROXY": extend_no_proxy(
            source.get("NO_PROXY", ""), namespace.broker_alias
        ),
        "CDC_UI_NO_PROXY_LOWER": extend_no_proxy(
            source.get("no_proxy", ""), namespace.broker_alias
        ),
        "LAKEHOUSE_BIND_IP": bind,
        "CDC_UI_PORT": str(port),
    }


def runtime_record():
    """Gitでレビューした短期例外を、コード内の厳密な照合条件と結ぶ。"""
    try:
        if IMAGE_LOCK.is_symlink() or IMAGE_LOCK.stat().st_size > 8192:
            raise ValueError("画像固定記録の型または容量が不正です。")
        record = json.loads(IMAGE_LOCK.read_text(encoding="utf-8"))
        expected = {
            "image": cdc_ui_scan.IMAGE,
            "platform": "linux/amd64",
            "index": cdc_ui_scan.INDEX,
            "config": cdc_ui_scan.CONFIG,
            "approval": "isolated-poc-exception",
            "excepted_cves": sorted(cdc_ui_scan.IDS),
            "scope": "short-lived-authenticated-isolated-lan-poc",
            "ingress": {
                "image": cdc_ui_scan.INGRESS_IMAGE,
                "platform": "linux/amd64",
                "config": cdc_ui_scan.INGRESS_CONFIG,
                "scope": "os-pkgs/alpine",
                "source": {"id": "alpine", "name": "Alpine Secdb"},
                "severity": "UNKNOWN",
                "status": "fixed",
                "excepted_rows": [
                    [*key, *versions]
                    for key, versions in sorted(
                        cdc_ui_scan.INGRESS_UNKNOWN_ROWS.items()
                    )
                ],
            },
        }
        if record != expected:
            raise ValueError("画像固定記録が承認範囲と一致しません。")
    except (OSError, ValueError):
        raise ImageNotApproved("承認済みイメージ記録が不適合です。") from None
    return record


def selected_image(action, *, isolated_poc=False):
    """起動はローカル記録のみを検証し、停止は承認失効後も許可する。"""
    if action in ("ps", "stop"):
        return cdc_ui_scan.IMAGE
    if action == "up" and not isolated_poc:
        raise ImageNotApproved("隔離PoCの明示が必要です。")
    return runtime_record()["image"]


def validate_poc_bind(bind):
    """公開IPv4等を拒否し、ループバックと既存の隔離LAN設定を維持する。"""
    address = ipaddress.IPv4Address(bind)
    lan_ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    if not (
        address.is_loopback
        or address.is_unspecified  # 独立したアクセス制限を運用者が確認する。
        or any(address in ipaddress.IPv4Network(net) for net in lan_ranges)
    ):
        raise ImageNotApproved("隔離LAN以外へのバインドを許可しません。")


def validate_runtime_images(config):
    """Composeに渡る両イメージとplatformが承認記録どおりか確認する。"""
    expected = {
        "cdc-ui": cdc_ui_scan.IMAGE,
        "cdc-ui-ingress": cdc_ui_scan.INGRESS_IMAGE,
    }
    services = config["services"]
    if set(services) != set(expected) or any(
        services[service]["image"] != image
        or services[service]["platform"] != "linux/amd64"
        for service, image in expected.items()
    ):
        raise ImageNotApproved("Composeのイメージ固定情報が不適合です。")


def validate_read_only_access(config):
    """閲覧設定と入口の固定bindが両方有効な場合にだけ起動を許す。"""
    services = config["services"]
    settings = services["cdc-ui"]["environment"]
    mounts = services["cdc-ui-ingress"]["volumes"]
    sources = {
        METHOD_POLICY_TARGET: method_policy_path(read_only=True),
        INGRESS_CONFIG_TARGET: REPOSITORY / "infra/cdc-ui/ingress.conf",
    }
    if (
        settings.get("AUTH_TYPE") != "LOGIN_FORM"
        or settings.get("KAFKA_CLUSTERS_0_READONLY") != "true"
        or settings.get("MCP_ENABLED") != "false"
        or settings.get("DYNAMIC_CONFIG_ENABLED") != "false"
        or services["cdc-ui"].get("ports")
    ):
        raise ImageNotApproved("Composeの閲覧専用ポリシーが不適合です。")
    for target, source in sources.items():
        matches = [mount for mount in mounts if mount.get("target") == target]
        if (
            len(matches) != 1
            or matches[0].get("type") != "bind"
            or matches[0].get("read_only") is not True
            or matches[0].get("source") != str(source)
            or matches[0].get("bind", {}).get("create_host_path") is not False
        ):
            raise ImageNotApproved("Composeの入口設定が不適合です。")


def verify_compose_images(command, environment, *, read_only=False):
    """設定の描画のみ行い、不一致や不正な出力は起動前に拒否する。"""
    try:
        result = subprocess.run(
            command + ["config", "--format", "json"],
            env=environment,
            cwd=REPOSITORY,
            capture_output=True,
            check=True,
        )
        model = json.loads(result.stdout)
        validate_runtime_images(model)
        if read_only:
            validate_read_only_access(model)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.CalledProcessError,
    ):
        raise ImageNotApproved("イメージ固定情報を確認できません。") from None


def main(argv=None):
    """専用プロジェクトの構成検査・起動・停止だけを実行する。"""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "action", choices=("init", "check", "up", "ps", "stop")
    )
    parser.add_argument(
        "--directory",
        type=Path,
        default=Path.home() / ".config" / "lakehouse-foundation-r" / "cdc-ui",
    )
    parser.add_argument("--scan-report", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--ingress-scan-report", type=Path, help=argparse.SUPPRESS
    )
    parser.add_argument("--isolated-poc", action="store_true")
    parser.add_argument("--namespace-config", type=Path)
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="独立の閲覧専用Composeを使用します (起動・停止とも同じ指定)",
    )
    options = parser.parse_args(argv)
    try:
        if options.action == "init":
            initialize(options.directory)
            print("CDC UI用の資格情報を作成しました。値は表示しません。")
            return 0
        namespace = (
            load_namespace_config(options.namespace_config)
            if options.namespace_config is not None
            else DEFAULT_NAMESPACE
        )
        environment = compose_environment(
            options.directory,
            os.environ,
            namespace,
            read_only=options.read_only,
        )
        environment["CDC_UI_IMAGE"] = selected_image(
            options.action,
            isolated_poc=options.isolated_poc,
        )
        if options.action == "up":
            validate_poc_bind(environment["LAKEHOUSE_BIND_IP"])
    except FileExistsError:
        parser.exit(2, "既存の資格情報は上書きしません。\n")
    except ImageNotApproved:
        parser.exit(
            2,
            "隔離PoCの指定または固定イメージの承認記録に問題があります。\n",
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
        UI_PROJECT + "-read-only" if options.read_only else UI_PROJECT,
        "--env-file",
        "/dev/null",
        "-f",
        str(REPOSITORY / "poc/compose.cdc.ui.yaml"),
    ]
    if options.action == "up" or (
        options.action == "check" and options.read_only
    ):
        try:
            verify_compose_images(
                command, environment, read_only=options.read_only
            )
        except ImageNotApproved:
            parser.exit(2, "Composeの実行条件が不適合です。\n")
        if options.action == "check":
            return 0
    return subprocess.run(
        command + actions[options.action],
        env=environment,
        cwd=REPOSITORY,
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
