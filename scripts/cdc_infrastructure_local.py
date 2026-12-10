"""短期・閉域PoCのローカルイメージを不変なIDに結び付ける。"""

import io
import json
import os
import re
import selectors
import subprocess
import tarfile
import time
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

IMAGE_KEYS = ("KAFKA_IMAGE", "CONNECT_IMAGE")
IMAGE_ID = r"sha256:[a-f0-9]{64}"
SQLSERVER_JAR = "debezium-connector-sqlserver-3.6.4.Final.jar"
SQLSERVER_CLASS = "io/debezium/connector/sqlserver/SqlServerConnector.class"
ROOTS = ("connect", "external_libs")
FORBIDDEN = ("/io/debezium/connector/oracle/", "/io/apicurio/")
MAX_TAR = 768 * 1024 * 1024
MAX_JAR = 96 * 1024 * 1024
MAX_FILES = 20000
MAX_ZIP_ENTRIES = 60000
PLUGIN_ERROR = "LOCAL_POC_PLUGIN_INVENTORY_UNVERIFIED"
PROBE = """
set -eu
test ! -e /kafka/connect/debezium-connector-oracle
test ! -e /kafka/external_libs/apicurio
found=$(find /kafka -iname '*apicurio*' -o -iname '*debezium*oracle*')
test -z "$found"
test "$(command -v java)" = /opt/connect-java/bin/java
exec java -version
"""


class LocalImageError(ValueError):
    """非公開値を含まない、ローカルPoC専用の固定診断。"""


def require(condition, reason):
    """照合不能時は続行しない。"""
    if not condition:
        raise LocalImageError(reason)


def check_reference(key, reference, environment):
    """ローカル専用タグとCIとの排他条件だけを確認する。"""
    prefix = "CDC_INFRA_" + key.removesuffix("_IMAGE") + "_CI_IMAGE_"
    require(
        all(
            prefix + field not in environment
            for field in ("CONFIG", "MANIFEST")
        )
        and all(
            environment.get(key, "").casefold() not in {"true", "1"}
            for key in ("CI", "GITHUB_ACTIONS")
        ),
        "LOCAL_POC_MODE_CONFLICT",
    )
    kind = key.removesuffix("_IMAGE").lower()
    require(
        re.fullmatch(
            rf"foundation-r-cdc-infra-{kind}:main-[0-9a-f]{{12}}", reference
        ),
        "LOCAL_POC_TAG_INVALID",
    )


def identify(invoke, reference):
    """pullせずにローカルデーモンのlinux/amd64イメージIDを返す。"""
    code, raw, _ = invoke(
        [
            "image",
            "inspect",
            "--format",
            "{{json .Id}}\n{{json .Os}}\n{{json .Architecture}}",
            reference,
        ]
    )
    result = [json.loads(line) for line in raw.splitlines()]
    require(
        code == 0
        and len(result) == 3
        and isinstance(result[0], str)
        and re.fullmatch(IMAGE_ID, result[0])
        and result[1:] == ["linux", "amd64"],
        "LOCAL_POC_IMAGE_NOT_LINUX_AMD64",
    )
    return result[0]


def forbid_plugin(name):
    """配布ファイル名ではなく、実際のJavaパッケージで除外を判定する。"""
    require(
        not any(prefix in "/" + name for prefix in FORBIDDEN),
        "LOCAL_POC_FORBIDDEN_PLUGIN",
    )


def plugin_tree(stream, root):
    """Docker cpのtarを展開せずに読み、対象ルートのクラスを静的に調べる。"""
    sqlserver = False
    seen = set()
    try:
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for entry in archive:
                path = PurePosixPath(entry.name)
                require(
                    len(seen) < MAX_FILES
                    and path.parts
                    and path.parts[0] == root
                    and ".." not in path.parts
                    and path not in seen
                    and (entry.isdir() or entry.isfile()),
                    PLUGIN_ERROR,
                )
                seen.add(path)
                forbid_plugin(path.as_posix())
                if not entry.isfile():
                    continue
                with archive.extractfile(entry) as jar:
                    magic = jar.read(4)
                    if path.suffix.casefold() not in {
                        ".jar",
                        ".zip",
                    } and not magic.startswith(b"PK"):
                        continue
                    require(4 <= entry.size <= MAX_JAR, PLUGIN_ERROR)
                    with ZipFile(io.BytesIO(magic + jar.read())) as zipped:
                        listing = zipped.namelist()
                        require(len(listing) <= MAX_ZIP_ENTRIES, PLUGIN_ERROR)
                        for name in listing:
                            forbid_plugin(name)
                        if path.parts == (
                            "connect",
                            "debezium-connector-sqlserver",
                            SQLSERVER_JAR,
                        ):
                            require(
                                listing.count(SQLSERVER_CLASS) == 1,
                                "LOCAL_POC_SQLSERVER_PLUGIN_MISMATCH",
                            )
                            with zipped.open(SQLSERVER_CLASS) as class_file:
                                sqlserver = class_file.read(
                                    4
                                ) == bytes.fromhex("cafebabe")
    except (tarfile.TarError, BadZipFile, KeyError, OSError) as error:
        raise LocalImageError(PLUGIN_ERROR) from error
    require(PurePosixPath(root) in seen, PLUGIN_ERROR)
    return sqlserver


class LimitedArchive:
    """Dockerのtar入力を期限・転送量つきで逐次読む。"""

    def __init__(self, file, selector, until):
        """外部プロセスに読み取りを無期限に待たされない。"""
        self.file = file
        self.selector = selector
        self.until = until
        self.remaining = MAX_TAR

    def read(self, size):
        """必要な分だけ読み、上限超過やタイムアウトは拒否する。"""
        timeout = self.until - time.monotonic()
        require(timeout > 0 and self.selector.select(timeout), PLUGIN_ERROR)
        data = os.read(self.file.fileno(), min(size, self.remaining + 1))
        self.remaining -= len(data)
        require(self.remaining >= 0, PLUGIN_ERROR)
        return data


def copy_plugin_tree(docker, environment, ident, root):
    """限定ディレクトリだけを転送し、起動前にtar/JARのクラスを確認する。"""
    require(root in ROOTS, PLUGIN_ERROR)
    until = time.monotonic() + 120
    try:
        with (
            subprocess.Popen(
                [*docker, "cp", f"{ident}:/kafka/{root}", "-"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                env=environment,
            ) as process,
            selectors.DefaultSelector() as selector,
        ):
            try:
                selector.register(process.stdout, selectors.EVENT_READ)
                stream = LimitedArchive(process.stdout, selector, until)
                sqlserver = plugin_tree(stream, root)
                while stream.read(64 * 1024):
                    pass
                require(
                    process.wait(timeout=max(0, until - time.monotonic()))
                    == 0,
                    PLUGIN_ERROR,
                )
                return sqlserver
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LocalImageError(PLUGIN_ERROR) from error


def verify_connect(invoke, image_id, java_safe, inspect_tree):
    """ホストのファイルや認証を渡さず、同じIDのConnectだけを一時調査する。"""
    code, output, _ = invoke(
        [
            "create",
            "--pull=never",
            "--platform=linux/amd64",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=1001",
            "--pids-limit=64",
            "--memory=512m",
            "--no-healthcheck",
            "--entrypoint=/bin/sh",
            image_id,
            "-c",
            PROBE,
        ]
    )
    ident = output.strip()
    require(
        code == 0 and re.fullmatch(r"[0-9a-f]{64}", ident),
        "LOCAL_POC_PROBE_CREATE_FAILED",
    )
    try:
        for root in ROOTS:
            sqlserver = inspect_tree(ident, root)
            if root == "connect":
                require(sqlserver, "LOCAL_POC_SQLSERVER_PLUGIN_MISMATCH")
        code, stdout, stderr = invoke(["start", "--attach", ident])
        output = stdout + stderr
        require(
            code == 0
            and java_safe(output)
            and re.search(r"\bTemurin(?:[-+\s)]|$)", output),
            "LOCAL_POC_CONNECT_PROBE_FAILED",
        )
    finally:
        code, _, _ = invoke(["rm", "-f", "-v", ident])
        require(code == 0, "LOCAL_POC_PROBE_CLEANUP_FAILED")
