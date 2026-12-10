#!/usr/bin/env python3
"""公開ソースとGit履歴を、特権やネットワークなしで検査する。

機密語と実際の資格情報は指定されたGit外の入力から照合する。
結果に出すのはルールと位置だけで、照合した内容は表示しない。
"""

import argparse
import hashlib
import ipaddress
import json
import netrc
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from xml.parsers import expat

ROOT = Path(__file__).resolve().parents[2]
MAX_TEXT_BYTES = 8 * 1024 * 1024
# 目視とメタデータを確認した画像だけ、SHA-256で検査対象を固定する。
# 差し替え時は内容を確認してハッシュを追加し、履歴用に既存の値も残す。
REVIEWED_PNG_SHA256 = {
    "docs/native/images/foundation-r-structure.png": {
        "cc916f200fefd81048f59fa78d20baeabe78eed6a9bd7b874b6afd906770abec",
        "5d67264315b9ed909b0d67389e02928ff998322f66122c844d8842426195961b",
    },
    "docs/native/images/rill-production-demo.png": {
        "c15851ebada80f40521d63d88a0bdf936b2764542b4a36bb96f9c41f20a84e9d",
    },
    "docs/native/images/marimo-factory-demo.png": {
        "f61e94b8bdbb8de17fd338caff41d95781b46807532393deb64b61fed7428471",
    },
    "docs/native/images/operations-portal.png": {
        "d1ccc85456357439b6ca1044e8fabd375bd3610dc0cddfbf4de0a1d81a85f4da",
        "1b531a470896bfca41a5eb887d77ec74d1031357b44b8fad436a436e030957ec",
    },
    "docs/native/images/foundation-r-overview.png": {
        "d53fb6a1959c51ea10040aedb060ed23497e4799ec948c4a8f42f6aba50f02b9",
        "d1b690b84c31a7ace7636298c124b2ca3b63e12cbff22a546d652b247125c7ca",
        "2bf660d2a198b42ecf4f246d8e58dab0ac60edb33c1d05f364b3a4cd1f178f27",
        "58507200eb6f419fd7147520287f951c980702ec423cad8e1588d1eca8cf91aa",
    },
    "docs/native/images/data-browser-demo.png": {
        "9ccc32c03a619fc1f668a65dddcc2f9aaf123f2bc8de162d991b9e798a4abfd8",
        "b82c0fdfea442ce5ea62d45c3c9fbf334299a4fed3daeea560b2c74ad43434e0",
        "17311468366dcb3ddc4964e1fc1c8a00603a1b174ad05c31c36e11047bcfe338",
        "e5a2f3d37f2857efc41da18dc0510fe865992757d7bc74d0d39acb4349828e2c",
    },
    "docs/native/images/runtime-demo.png": {
        "ad58cf86ce0415fc2bf224604659e62c2ca8645aee15270ee538effacc202943",
        "cb7a36ba8780993c8f5a24fd45b1d010f1a419024b01b090ba5206ddce2e327c",
        "0f36bc0a0c5ec5f6691f4990a24ccc66cecad72530ccb25e5389993ee873445d",
        "7db25e0b7cc1c46713bd4ae0d4908425fad04caf099b88458fff2478a4af1d7a",
        "6adf680ec34e760609cdaf494d2d7a20041b43c92df497ba2be5fe11565835f2",
    },
    "docs/native/images/openobserve-runtime.png": {
        "e85d899e2a522354ef32c04c3c494fed3f3b0f694de2de82900e41ed425410dc",
        "c0b79ac7197063ecdca5c4c5fd824628fd9921964861a4b8bbae5f9f669f906a",
    },
    "docs/native/images/iceberg-metadata.png": {
        "2081bca6c5b85bdb6710fc764b7f9ecff60cd3c87e30dd78665e530928443c10",
    },
}
# CAまたはビルド用secretの空ファイルは、作業木・ステージ・履歴で空を保つ。
EMPTY_CA_SOURCE = "infra/proxy/empty-ca.pem"
PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
FORBIDDEN_PARTS = {
    ".aws",
    ".codex",
    ".credentials",
    ".docker",
    ".secrets",
    ".ssh",
    ".venv",
    "__pycache__",
    "backups",
    "data",
    "landing",
    "runtime",
    "secrets",
    "venv",
    "volumes",
}
LOCAL_CACHE_PARTS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
}
FORBIDDEN_SUFFIXES = {
    ".netrc",
    ".bak",
    ".crt",
    ".db",
    ".key",
    ".log",
    ".p12",
    ".pem",
    ".pfx",
    ".pyc",
    ".sqlite",
    ".sqlite3",
}
# 全履歴を検査するため、過去に使った固定コンテナユーザー名も保持する。
CONTAINER_USERS = {"airflow", "curl_user", "jovyan", "node", "nonroot", "rill"}
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?")
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
SVG_TAG = re.compile(rb"<(?:[^>\"']|\"[^\"]*\"|'[^']*')*>")
SVG_ATTRIBUTE = re.compile(
    rb"([A-Za-z_:][\w:.-]*)\s*=\s*([\"'])(.*?)\2", re.DOTALL
)
SVG_GEOMETRY = {
    b"d",
    b"points",
    b"viewBox",
    b"transform",
    b"gradientTransform",
    b"patternTransform",
    b"x",
    b"y",
    b"x1",
    b"x2",
    b"y1",
    b"y2",
    b"cx",
    b"cy",
    b"r",
    b"rx",
    b"ry",
    b"width",
    b"height",
    b"stroke-width",
    b"stroke-dasharray",
    b"stroke-dashoffset",
}
SVG_PATH_VALUE = re.compile(rb"[MmZzLlHhVvCcSsQqTtAaEe0-9+.,\s-]*")
SVG_NUMERIC_VALUE = re.compile(rb"[Ee0-9+.,\s-]*")
# 所有的量指定子を使い、不正で長い属性のバックトラックを防ぐ。
SVG_TRANSFORM_VALUE = re.compile(
    rb"\s*+(?:(?:matrix|translate|scale|rotate|skewX|skewY)"
    rb"\s*+\([Ee0-9+.,\s-]++\)\s*+,?\s*+)*+"
)
HOME_PATH = re.compile(r"/home/([A-Za-z0-9_.-]+)(?=/|[\s\"':),]|$)")
SENSITIVE_KEY = re.compile(
    r"(?i)(password|passwd|secret|token|credential|api[_-]?key|access[_-]?key)"
)
RULES = {
    "private-key": re.compile(
        r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----"
    ),
    "github-token": re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
    ),
    "api-token": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    "aws-access-key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "bearer-token": re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
    "literal-secret": re.compile(
        r"(?i)\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)"
        r"\b\s*[:=]\s*[\"'][A-Za-z0-9/+_.=-]{20,}[\"']"
    ),
}


@dataclass(frozen=True)
class Finding:
    """機密の文字列を保持せず、検出ルールとソース位置を示す。"""

    location: str
    line: int
    rule: str


def git(root, *arguments):
    """読取専用のGitサブコマンドだけを実行し、標準エラーは内部に保持する。"""
    environment = dict(os.environ)
    # 部分クローンでオブジェクトが欠けても、外部から取得せず失敗にする。
    environment["GIT_NO_LAZY_FETCH"] = "1"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    # この抑止機能が無い旧版Gitでも、通信への切り替えを禁止する。
    environment["GIT_ALLOW_PROTOCOL"] = ""
    result = subprocess.run(
        ["git", "--no-pager", "-C", str(root), *arguments],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        raise ValueError("Git inspection failed; command output was hidden.")
    return result.stdout


def is_repository(root):
    """指定のディレクトリ自体がチェックアウトのルートであることを求める。"""
    try:
        top = git(root, "rev-parse", "--show-toplevel").decode().strip()
    except (OSError, ValueError):
        return False
    return Path(top).resolve() == root


def external_path(value, root, directory=False):
    """公開対象のソースツリー内にある非公開入力は拒否する。"""
    path = Path(value).expanduser().resolve()
    if path.is_relative_to(root):
        raise ValueError("Private scan inputs must be outside the source.")
    if directory and not path.is_dir():
        raise ValueError("Private credential directory was not found.")
    if not directory and not path.is_file():
        raise ValueError("Private deny file was not found.")
    return path


def credential_values(value, key=""):
    """JSONから認証情報に該当する末端の値だけを抽出する。

    ユーザー名とラベルは抽出から除外する。
    """
    if isinstance(value, dict):
        for name, item in value.items():
            yield from credential_values(item, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from credential_values(item, key)
    elif isinstance(value, str) and SENSITIVE_KEY.search(key):
        if len(value) >= 8:
            yield value


def private_inputs(args, root):
    """外部の拒否語句と実際の機密値を読み込み、表示はしない。"""
    terms = set()
    secrets = set()
    if args.deny_file:
        path = external_path(args.deny_file, root)
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                if len(line.strip()) < 3:
                    raise ValueError(
                        "Private deny terms need three characters."
                    )
                terms.add(line.strip().casefold())
    if args.secret_dir:
        parent = external_path(args.secret_dir, root, directory=True)
        for path in parent.rglob("*"):
            if path.is_symlink():
                raise ValueError(
                    "Private credential symlinks are unsupported."
                )
            if not path.is_file():
                continue
            if path.stat().st_size > MAX_TEXT_BYTES:
                raise ValueError("A private credential file is too large.")
            if path.name.casefold().endswith(".netrc"):
                try:
                    hosts = netrc.netrc(path).hosts
                except netrc.NetrcParseError:
                    raise ValueError("Invalid private netrc syntax.") from None
                secrets.update(
                    password
                    for _, _, password in hosts.values()
                    if password and len(password) >= 8
                )
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeError:
                continue
            try:
                secrets.update(credential_values(json.loads(text)))
            except ValueError:
                pass
            for line in text.splitlines():
                name, separator, value = line.partition("=")
                # ログやスクリプトには != などの比較式が含まれ得る。
                # 左辺がキーの場合だけ、環境変数の代入として受け付ける。
                if (
                    separator
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                    and SENSITIVE_KEY.search(name)
                ):
                    value = value.strip().strip("\"'")
                    if len(value) >= 8:
                        secrets.add(value)
            # 1行のトークンファイルには代入文やJSON構造がない。
            value = text.strip()
            if (
                "\n" not in value
                and len(value) >= 20
                and not any(char.isspace() for char in value)
                and not value.startswith(("{", "[", "#"))
            ):
                secrets.add(value)
    return terms, secrets


def path_rule(name):
    """強制追加された場合も、非公開ファイルや実行時生成物を識別する。"""
    path = PurePosixPath(name)
    if any(part.casefold() in FORBIDDEN_PARTS for part in path.parts):
        return "private-or-runtime-path"
    base = path.name.casefold()
    template = base.endswith((".env.example", ".env.template"))
    if not template and (
        base == ".env" or base.startswith(".env.") or base.endswith(".env")
    ):
        return "private-env-file"
    if path.suffix.casefold() in FORBIDDEN_SUFFIXES:
        return "private-or-runtime-file"
    if base in {".netrc", "id_rsa", "id_ed25519"}:
        return "private-credential-file"
    return None


def permitted_ip(value):
    """ループバックと標準的なネットワーク定数を許可し、非公開ホストは拒否する。"""
    address_text = value.partition("/")[0]
    try:
        address = ipaddress.ip_address(address_text)
    except ValueError:
        # ドット区切りのバージョン番号として扱う。IPv4アドレスではない。
        return True
    if address.is_loopback or address == ipaddress.ip_address("0.0.0.0"):
        return True
    if "/" in value:
        try:
            network = ipaddress.ip_network(value, strict=True)
        except ValueError:
            return False
        shared = ipaddress.ip_network("100.64.0.0/10")
        return network == shared or (
            network.prefixlen < 32
            and any(network.subnet_of(private) for private in PRIVATE_NETWORKS)
        )
    return False


def svg_ip_text(name, text):
    """IP検査時だけ、正しいSVG図形属性を改行を保って伏せる。"""
    if PurePosixPath(name).suffix.casefold() != ".svg":
        return text
    source = text.encode("utf-8")
    parser = expat.ParserCreate(namespace_separator="}")
    spans = []
    root = None

    def reject_doctype(*_):
        """DTDや実体を含む入力は、全体をそのままIP検査に通す。"""
        raise ValueError("SVG geometry masking does not process DTDs.")

    def start_element(element, _):
        """XMLの属性の位置を特定し、コメントと本文は除外する。"""
        nonlocal root
        if root is None:
            root = element
        if root not in {"svg", SVG_NAMESPACE + "}svg"}:
            return
        if "}" in element and not element.startswith(SVG_NAMESPACE + "}"):
            return
        tag = SVG_TAG.match(source, parser.CurrentByteIndex)
        if tag is None:
            return
        for attribute in SVG_ATTRIBUTE.finditer(tag.group()):
            key, _, value = attribute.groups()
            if key not in SVG_GEOMETRY:
                continue
            if key == b"d":
                grammar = SVG_PATH_VALUE
            elif key.endswith(b"Transform") or key == b"transform":
                grammar = SVG_TRANSFORM_VALUE
            else:
                grammar = SVG_NUMERIC_VALUE
            if grammar.fullmatch(value):
                spans.append(
                    (
                        tag.start() + attribute.start(3),
                        tag.start() + attribute.end(3),
                    )
                )

    parser.StartElementHandler = start_element
    parser.StartDoctypeDeclHandler = reject_doctype
    try:
        parser.Parse(source, True)
    except (expat.ExpatError, ValueError):
        return text
    masked = bytearray(source)
    for start, end in spans:
        masked[start:end] = bytes(
            char if char in (10, 13) else 32 for char in source[start:end]
        )
    return masked.decode("utf-8")


def example_ip_text(name, text):
    """固定サンプルの既知leafだけをIP検査から除外し原文検査は保つ。"""
    spans = []
    if name == "infra/app_portal/site/catalog.example.json":
        # JSON全体を検証する。重複キーも曖昧なので例外を認めない。
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result

        try:
            json.loads(text, object_pairs_hook=unique_object)
        except ValueError:
            return text
        allowed = {
            ("lan_host",): ".".join(("192", "0", "2", "4")),
            ("tailscale_host",): ".".join(("198", "51", "100", "14")),
            ("lakehouse_lan_guide_url",): "http://"
            + ".".join(("192", "0", "2", "103"))
            + ":18000/",
            ("apps", 0, "endpoints", 1, "url"): "https://"
            + ".".join(("192", "0", "2", "103"))
            + ":8501/",
            ("apps", 1, "endpoints", 1, "url"): "https://"
            + ".".join(("192", "0", "2", "103"))
            + ":28501/",
        }
        decoder = json.JSONDecoder()

        def walk(offset, path):
            """検証済みJSONを位置付きで辿り、対象値の文字範囲だけを記録。"""
            while text[offset].isspace():
                offset += 1
            start = offset
            if text[offset] in "{[":
                mapping = text[offset] == "{"
                end = "}" if mapping else "]"
                offset += 1
                index = 0
                while True:
                    while text[offset].isspace():
                        offset += 1
                    if text[offset] == end:
                        return offset + 1
                    if mapping:
                        key, offset = decoder.raw_decode(text, offset)
                        while text[offset].isspace():
                            offset += 1
                        offset += 1  # 検証済みのコロン
                    else:
                        key = index
                    offset = walk(offset, path + (key,))
                    index += 1
                    while text[offset].isspace():
                        offset += 1
                    if text[offset] == ",":
                        offset += 1
            value, offset = decoder.raw_decode(text, offset)
            if path in allowed and value == allowed[path]:
                spans.append((start, offset))
            return offset

        walk(0, ())
    elif name == "tests/test_preflight.py":
        # RFC 5737の経路診断fixtureに使う3つの値だけを認める。
        route_fixtures = r'"(192\.0\.2\.(?:0/24|4)|198\.51\.100\.0/24)"'
        spans.extend(
            match.span(1) for match in re.finditer(route_fixtures, text)
        )
    elif name == "infra/sail/Dockerfile":
        # 汎用versionではなく、この依存zipと既知配置の構文だけを許可。
        version = r"py4j-0\.10\.9\.9-src\.zip"
        patterns = (
            r"^COPY --from=\S+ /opt/spark/python/lib/pyspark\.zip "
            r"(/opt/spark/python/lib/" + version + r") /opt/spark-python/$",
            r"^    PYTHONPATH=/opt/lakehouse:/opt/spark-python/pyspark\.zip:"
            r"(/opt/spark-python/" + version + r")$",
        )
        for pattern in patterns:
            spans.extend(
                match.span(1)
                for match in re.finditer(pattern, text, re.MULTILINE)
            )
    masked = list(text)
    for start, end in spans:
        masked[start:end] = [
            char if char in "\r\n" else " " for char in text[start:end]
        ]
    return "".join(masked)


# 旧パスはGit履歴に残る。作業ツリーの旧パスには例外を適用しない。
CDC_INFRA_HISTORICAL_JVM_PATHS = {
    "infra/cdc-stage3/kafka.Dockerfile": (
        "infra/cdc-infrastructure/kafka.Dockerfile"
    ),
    "infra/cdc-stage3/connect.Dockerfile": (
        "infra/cdc-infrastructure/connect.Dockerfile"
    ),
    "infra/cdc-stage3/images.lock.json": (
        "infra/cdc-infrastructure/images.lock.json"
    ),
    "scripts/cdc_stage3_images.py": "scripts/cdc_infrastructure_images.py",
    "docs/reviews/cdc-stage3-infrastructure.md": (
        "docs/reviews/cdc-infrastructure.md"
    ),
    "tests/test_cdc_stage3.py": "tests/test_cdc_infrastructure.py",
    "tests/test_cdc_stage3_acceptance.py": (
        "tests/test_cdc_infrastructure_acceptance.py"
    ),
}


def cdc_infra_jvm_ip_text(name, text, *, history=False):
    """Temurin公表値の固定Java構文だけをIPv4候補から除く。"""
    if history:
        name = CDC_INFRA_HISTORICAL_JVM_PATHS.get(name, name)
    patched = r"21\.0\.13\.1"
    stock = r"21\.0\.12\.1"
    ubi_current = (
        "fa0a977a72b614d76ac4b73c740e87d3fa59ab325d98bd25b35f5dfb31a4e7b9"
    )
    ubi_history = (
        ubi_current,
        "5c7ee752acfcb8c3eb961eecb8ec4b489ba3a4fd908db01854d90d177f312acd",
        "d143795277f77ebba5315b1a2d896fca4527bb9971ddd80db0e85ddf162b6999",
    )
    connect_java = (
        r"(?:connect-java|stage3-java)" if history else "connect-java"
    )
    docker = {
        "infra/cdc-infrastructure/kafka.Dockerfile": (
            "alpine",
            "c788d7d9ddc1cf0cf38a1735e14792eb2ff4dc6886e9658771095b7e36a69523",
            r"ENV JAVA_VERSION=jdk-{java}\+2 JAVA_TOOL_OPTIONS=-Xshare:off",
        ),
        "infra/cdc-infrastructure/connect.Dockerfile": (
            "ubi9-minimal",
            "(?:" + "|".join(ubi_history) + ")" if history else ubi_current,
            rf"ENV JAVA_HOME=/opt/{connect_java} JAVA_VERSION=jdk-{{java}}\+2 "
            rf"PATH=/opt/{connect_java}/bin:\$\{{PATH\}}",
        ),
    }
    allowed = {
        "infra/cdc-infrastructure/images.lock.json": (
            r'^    "tag": "({java})_2-jre-(?:alpine|ubi9-minimal)",$',
        ),
        "scripts/cdc_infrastructure_images.py": (
            r'^        "({java})_2-jre-(?:alpine|ubi9-minimal)",$',
        ),
        "docs/reviews/cdc-infrastructure.md": (
            r"^  brokerとConnectの\*\*実際に起動した\*\*JVMそれぞれで"
            r"Java ({java})\+2以上の$",
        ),
        "tests/test_cdc_infrastructure.py": (
            r'^            \("({java})", "[12]", (?:False|True)\),$',
            r'^            \("(' + stock + r')", "2", False\),$',
        ),
        "tests/test_cdc_infrastructure_acceptance.py": (
            r'^        self\.assert(?:False|True)\(check\("({java})'
            r'\+(?:1-LTS|2-ea|2-LTS)"\)\)$',
        ),
    }
    if not history:
        docker.pop("infra/cdc-infrastructure/connect.Dockerfile")
    if name in docker:
        os_name, digest, env = docker[name]
        patterns = (
            r"^FROM eclipse-temurin:({java})_2-jre-"
            + os_name
            + "@sha256:"
            + digest
            + " AS jre$",
            "^" + env.replace("{java}", "({java})") + "$",
        )
    else:
        patterns = allowed.get(name, ())
    # 最初のcaptureだけをマスクする。行の別の文字と全ての他検査はそのまま。
    masked = list(text)
    for rule in patterns:
        for match in re.finditer(
            rule.replace("{java}", patched), text, re.MULTILINE
        ):
            start, end = match.span(1)
            masked[start:end] = " " * (end - start)
    return "".join(masked)


def cdc_infra_fedora_rpm_ip_text(name, text, *, history=False):
    """既存のGit履歴に限り、公式RPM版を実IPと区別する。"""
    if not history:
        return text
    patched = r"25\.0\.5\.1\.2"
    rpm_name = r"java-25-openjdk(?:-crypto-adapter|-headless)?"
    if name == "infra/cdc-infrastructure/connect.Dockerfile":
        pattern = (
            r"^ADD --checksum=sha256:[0-9a-f]{64} "
            r"https://kojipkgs\.fedoraproject\.org/packages/java-25-openjdk/"
            rf"({patched})/1\.1\.fc44/data/signed/6d9f90a6/x86_64/"
            rf"{rpm_name}-({patched})-1\.1\.fc44\.x86_64\.rpm /rpms/$"
        )
    elif name in (
        "infra/cdc-infrastructure/fedora-rpms.lock",
        "infra/cdc-infrastructure/verify-fedora-rpms.sh",
    ):
        previous = r"25\.0\.4\.1\.1-1\.1"
        if history:
            previous += r"|25\.0\.5\.0\.8-3\.1"
        pattern = (
            rf"^{rpm_name}\|1\|({previous})\.fc44"
            rf"\|({patched})-1\.1\.fc44$"
        )
    else:
        return text
    masked = list(text)
    for match in re.finditer(pattern, text, re.MULTILINE):
        for group in (1, 2):
            start, end = match.span(group)
            masked[start:end] = " " * (end - start)
    return "".join(masked)


def scan_text(name, text, terms, secrets, *, history=False):
    """該当したポリシーを、ソース行や値を表示せずに報告する。"""
    findings = []
    ip_lines = cdc_infra_jvm_ip_text(
        name, example_ip_text(name, svg_ip_text(name, text)), history=history
    )
    ip_lines = cdc_infra_fedora_rpm_ip_text(
        name, ip_lines, history=history
    ).splitlines()
    for number, line in enumerate(text.splitlines(), 1):
        for rule, expression in RULES.items():
            if expression.search(line):
                findings.append(Finding(name, number, rule))
        if any(term in line.casefold() for term in terms):
            findings.append(Finding(name, number, "private-deny-term"))
        if any(value in line for value in secrets):
            findings.append(Finding(name, number, "private-credential-value"))
        if any(
            not permitted_ip(hit.group())
            for hit in IPV4.finditer(ip_lines[number - 1])
        ):
            findings.append(Finding(name, number, "concrete-ipv4-address"))
        if any(
            hit.group(1) not in CONTAINER_USERS
            for hit in HOME_PATH.finditer(line)
        ):
            findings.append(Finding(name, number, "personal-home-path"))
    return findings


def scan_blob(name, content, allowed_png, terms, secrets, *, history=False):
    """UTF-8のソースと、個別に確認したPNGを検査する。

    同じパスをCLIで許可しても、確認済み画像のハッシュ検査は適用する。
    検出結果には画像のバイト列もハッシュも含めない。
    """
    findings = []
    rule = path_rule(name)
    if rule and not (name == EMPTY_CA_SOURCE and content == b""):
        findings.append(Finding(name, 0, rule))
    for finding in scan_text(name, name, terms, secrets):
        findings.append(Finding(name, 0, finding.rule + "-in-path"))
    reviewed_digests = REVIEWED_PNG_SHA256.get(name)
    if reviewed_digests or name in allowed_png:
        if not name.endswith(".png") or not content.startswith(
            b"\x89PNG\r\n\x1a\n"
        ):
            findings.append(Finding(name, 0, "invalid-allowed-png"))
        elif reviewed_digests and (
            hashlib.sha256(content).hexdigest() not in reviewed_digests
        ):
            findings.append(Finding(name, 0, "reviewed-png-changed"))
        return findings
    if len(content) > MAX_TEXT_BYTES:
        return findings + [Finding(name, 0, "source-too-large-to-scan")]
    try:
        text = content.decode("utf-8")
    except UnicodeError:
        return findings + [Finding(name, 0, "unapproved-binary-source")]
    if "\x00" in text:
        return findings + [Finding(name, 0, "unapproved-binary-source")]
    return findings + scan_text(name, text, terms, secrets, history=history)


def index_entries(root):
    """Gitインデックスから、ステージ済みのパス、モード、blob IDを読む。"""
    for record in git(root, "ls-files", "--stage", "-z").split(b"\x00"):
        if record:
            metadata, path = record.split(b"\t", 1)
            mode, digest, stage = metadata.decode().split()
            if stage != "0":
                raise ValueError("Resolve index conflicts before publishing.")
            yield path.decode("utf-8"), mode, digest


def source_findings(root, repository, allowed_png, terms, secrets):
    """ステージ済みのblobと、現在の作業ツリーの版を両方検査する。"""
    findings = []
    count = 0
    if repository:
        entries = list(index_entries(root))
        if not entries:
            raise ValueError("No tracked sources; stage the intended files.")
        for name, mode, digest in entries:
            count += 1
            if mode not in {"100644", "100755"}:
                findings.append(Finding(name, 0, "symlink-or-submodule"))
                continue
            size = int(git(root, "cat-file", "-s", digest))
            if size > MAX_TEXT_BYTES:
                findings.append(Finding(name, 0, "source-too-large-to-scan"))
                continue
            staged = git(root, "cat-file", "blob", digest)
            findings.extend(
                scan_blob(name, staged, allowed_png, terms, secrets)
            )
            path = root / name
            if path.is_symlink():
                findings.append(Finding(name, 0, "working-tree-symlink"))
            elif path.is_file():
                with path.open("rb") as source:
                    current = source.read(MAX_TEXT_BYTES + 1)
                if current != staged:
                    findings.extend(
                        scan_blob(name, current, allowed_png, terms, secrets)
                    )
    else:
        # Git初期化前にも検査し、最初の公開コミットの準備に使う。
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root).as_posix()
            if any(part in LOCAL_CACHE_PARTS for part in path.parts):
                continue
            if path.is_symlink():
                findings.append(Finding(name, 0, "working-tree-symlink"))
            elif path.is_file():
                count += 1
                with path.open("rb") as source:
                    content = source.read(MAX_TEXT_BYTES + 1)
                findings.extend(
                    scan_blob(name, content, allowed_png, terms, secrets)
                )
    return findings, count


def history_findings(root, allowed_png, terms, secrets):
    """到達可能なツリーとコミット・タグの情報を検査する。

    同じblobを重複して検査しない。
    """
    findings = []
    seen = set()
    commits = git(root, "rev-list", "--all").decode().splitlines()
    for commit in commits:
        metadata = git(root, "cat-file", "commit", commit).decode()
        findings.extend(
            scan_text("commit:" + commit[:12], metadata, terms, secrets)
        )
        tree = git(root, "ls-tree", "-r", "-z", "--full-tree", commit)
        for record in tree.split(b"\x00"):
            if not record:
                continue
            metadata, raw_name = record.split(b"\t", 1)
            mode, kind, digest = metadata.decode().split()
            name = raw_name.decode("utf-8")
            label = "history:" + commit[:12] + ":" + name
            if mode not in {"100644", "100755"} or kind != "blob":
                findings.append(Finding(label, 0, "symlink-or-submodule"))
                continue
            if (name, digest) in seen:
                continue
            seen.add((name, digest))
            size = int(git(root, "cat-file", "-s", digest))
            if size > MAX_TEXT_BYTES:
                findings.append(Finding(label, 0, "source-too-large-to-scan"))
                continue
            for finding in scan_blob(
                name,
                git(root, "cat-file", "blob", digest),
                allowed_png,
                terms,
                secrets,
                history=True,
            ):
                findings.append(Finding(label, finding.line, finding.rule))
    tags = (
        git(
            root,
            "for-each-ref",
            "--format=%(objecttype) %(objectname)",
            "refs/tags",
        )
        .decode()
        .splitlines()
    )
    for tag in tags:
        kind, digest = tag.split()
        if kind == "tag":
            metadata = git(root, "cat-file", "tag", digest).decode()
            findings.extend(
                scan_text("tag:" + digest[:12], metadata, terms, secrets)
            )
    return findings, len(commits)


def main():
    """ローカルの公開前検査を実行し、値を含まない検出結果を表示する。"""
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "ローカル読取だけで公開候補を検査し、検出内容そのものは表示しません。"
            "終了値は0=検出なし、1=公開拒否の検出あり、2=検査未完了です。"
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="検査対象のソースルート。既定はこのscriptのリポジトリ",
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="Gitの全ローカル参照の到達可能履歴・commit/tag情報も検査する",
    )
    parser.add_argument(
        "--deny-file",
        type=Path,
        help="Git外の非公開照合リスト。1行1語で社内識別子等を追加検査する",
    )
    parser.add_argument(
        "--secret-dir",
        type=Path,
        help="Git外の秘密設定dir。実秘密値を内部で抽出し照合する（値は非表示）",
    )
    parser.add_argument(
        "--allow-png",
        action="append",
        default=[],
        help=(
            "公開を許可する合成PNGの相対path。複数指定可。"
            "PNG署名とpathを検査するが画像内容の機密性は別に確認"
        ),
    )
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if not root.is_dir():
            raise ValueError("The source root is not a directory.")
        terms, secrets = private_inputs(args, root)
        repository = is_repository(root)
        if args.history and not repository:
            raise ValueError("History inspection needs this checkout's Git.")
        findings, count = source_findings(
            root, repository, set(args.allow_png), terms, secrets
        )
        if not count:
            raise ValueError("No source files were found.")
        commits = 0
        if args.history:
            old, commits = history_findings(
                root, set(args.allow_png), terms, secrets
            )
            findings.extend(old)
    except (OSError, UnicodeError, ValueError):
        print(
            "ERROR: source inspection could not complete; check input paths, "
            "permissions, UTF-8 and Git state. No input values were printed.",
            file=sys.stderr,
        )
        return 2
    for finding in sorted(
        set(findings), key=lambda item: (item.location, item.line, item.rule)
    ):
        location = finding.location
        if scan_text("location", location, terms, secrets):
            location = "(redacted source path)"
        print(f"FAIL {location}:{finding.line} [{finding.rule}]")
    if findings:
        print("Publication check failed; matching contents were not printed.")
        return 1
    print(f"PASS: {count} source files; {commits} historical commits checked.")
    if not repository:
        print("Pre-init scan only. Repeat --history after staging/committing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
