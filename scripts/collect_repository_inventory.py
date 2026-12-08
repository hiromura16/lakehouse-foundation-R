#!/usr/bin/env python3
"""Collect non-secret static repository inventory evidence.

添付された収集コードを元に、追跡済みGit blobと安全な構造だけに限定する。

The collector reads tracked files only. It never executes repository code,
Docker, Compose, SQL, or network commands. Auto classification is evidence,
not a final catalog decision.
"""

from __future__ import annotations

# Pythonを通常の起動方法で呼んでも、作業木から依存をimportしない。
# ruff: noqa: E402
import sys

if __name__ == "__main__":
    prefixes = tuple(
        base.rstrip("/") + "/" + lib
        for base in {sys.base_prefix, sys.prefix, sys.base_exec_prefix}
        for lib in ("lib/", "lib64/", "Lib/")
    )
    sys.path[:] = [entry for entry in sys.path if entry.startswith(prefixes)]

import argparse
import ast
import json
import os
import posixpath
import re
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SECRET_PATH_RE = re.compile(
    r"(?i)(secret|credential|private|password|token|keyring)"
)
SECRET_KEY_RE = re.compile(
    r"(?i)(password|passwd|secret|token|private[_-]?key|"
    r"credential|connection[_-]?string|api[_-]?key)"
)
URL_RE = re.compile(r"https?://[^\s'\"<>]+")
JS_IMPORT_RE = re.compile(
    r"(?:from\s+|import\s*\()?[\"']([^\"']+\.(?:js|mjs|cjs))[\"']"
)
HTML_SCRIPT_RE = re.compile(r"<script[^>]+src=[\"']([^\"']+)[\"']", re.I)


def run_git(root: Path, *args: str, allow_failure: bool = False) -> str:
    """Gitの読取操作だけを実行し、外部ヘルパーと生のエラーを漏らさない。"""
    cp = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.untrackedCache=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        capture_output=True,
        check=False,
        env={
            **os.environ,
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
    )
    if cp.returncode and not allow_failure:
        raise SystemExit("GIT_READ_FAILED")
    return cp.stdout.decode("utf-8", "surrogateescape")


def dirty_tree(root: Path) -> bool:
    """サブモジュール稼働状態と既存フィルターは実行せずに確認する。"""
    names = run_git(
        root,
        "config",
        "--name-only",
        "--get-regexp",
        r"^filter\..*\.(clean|process|required)$",
        allow_failure=True,
    )
    overrides = []
    for key in names.splitlines():
        overrides.extend(
            ("-c", key + ("=false" if key.endswith(".required") else "="))
        )
    return bool(
        run_git(
            root,
            *overrides,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--ignore-submodules=dirty",
        )
    )


def repository_identity(root: Path) -> tuple[set[str], set[str]]:
    """ローカルGit設定から自リポジトリの識別子だけを内部取得する。"""
    owners: set[str] = set()
    prefixes: set[str] = set()
    values = run_git(
        root,
        "config",
        "--get-regexp",
        r"^remote\..*\.(url|pushurl)$",
        allow_failure=True,
    )
    for line in values.splitlines():
        _, _, value = line.partition(" ")
        if value.startswith("git@") and ":" in value:
            path = value.split(":", 1)[1]
        else:
            try:
                parts = urlsplit(value)
            except ValueError:
                continue
            path = parts.path if parts.hostname else ""
        components = path.removesuffix(".git").strip("/").casefold().split("/")
        if len(components) >= 2 and all(components):
            prefixes.add("/" + "/".join(components))
            owners.add(components[-2])
    return owners, prefixes


def tracked_files(root: Path, head: str) -> list[tuple[str, str, str]]:
    """作業木をたどらず、対象コミットのGit treeからモードとOIDを読む。"""
    rows = []
    for item in run_git(root, "ls-tree", "-rz", "--full-tree", head).split(
        "\0"
    ):
        if not item:
            continue
        raw, rel = item.split("\t", 1)
        mode, _, oid = raw.split()
        rows.append((rel, mode, oid))
    return rows


def git_blobs(root: Path, tracked, redactions):
    """対象blobだけを読み、リンク内容や機微ファイルのバイト列は読まない。"""
    allowed = [
        oid
        for rel, mode, oid in tracked
        if mode in {"100644", "100755"} and not SECRET_PATH_RE.search(rel)
    ]
    if not allowed:
        return {}
    command = ["git", "-C", str(root), "cat-file", "--batch"]
    env = {
        **os.environ,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    out = {}
    with tempfile.TemporaryFile() as requests:
        requests.write(("\n".join(allowed) + "\n").encode("ascii"))
        requests.seek(0)
        with subprocess.Popen(
            command,
            stdin=requests,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        ) as child:
            assert child.stdout is not None
            for requested in allowed:
                header = child.stdout.readline().split()
                if len(header) != 3 or header[:2] != [
                    requested.encode(),
                    b"blob",
                ]:
                    child.kill()
                    raise SystemExit("GIT_BLOB_READ_FAILED")
                length = int(header[2])
                if length > 2_000_000:
                    left = length
                    while left:
                        block = child.stdout.read(min(left, 64_000))
                        if not block:
                            child.kill()
                            raise SystemExit("GIT_BLOB_READ_FAILED")
                        left -= len(block)
                    redactions["blob-too-large"] += 1
                else:
                    out[requested] = child.stdout.read(length)
                if child.stdout.read(1) != b"\n":
                    child.kill()
                    raise SystemExit("GIT_BLOB_READ_FAILED")
            if child.wait():
                raise SystemExit("GIT_BLOB_READ_FAILED")
    return out


def language(path: Path) -> str:
    name = path.name.lower()
    suffix = path.suffix.lower()
    if name.startswith("dockerfile") or name.endswith(".dockerfile"):
        return "Dockerfile"
    return {
        ".py": "Python",
        ".sh": "Shell",
        ".bash": "Shell",
        ".zsh": "Shell",
        ".sql": "SQL",
        ".yaml": "YAML",
        ".yml": "YAML",
        ".json": "JSON",
        ".toml": "TOML",
        ".md": "Markdown",
        ".conf": "Config",
        ".cfg": "Config",
        ".ini": "Config",
        ".properties": "Properties",
        ".env": "Env",
        ".js": "JavaScript",
        ".mjs": "JavaScript",
        ".cjs": "JavaScript",
        ".html": "HTML",
        ".css": "CSS",
        ".xml": "XML",
    }.get(suffix, "Other")


def scope_hints(rel: str) -> list[str]:
    r = rel.lower()
    hints: list[str] = []
    rules = [
        ("tests/", "acceptance"),
        (".github/workflows/", "ci-only"),
        (".github/actions/", "ci-only"),
        ("evaluation", "comparative-evaluation"),
        ("poc", "isolated-poc"),
        ("isolated", "isolated-poc"),
        ("demo", "demo-only"),
        ("legacy", "legacy-compatibility"),
        ("deprecated", "deprecated"),
        ("cdc", "cdc-runtime"),
        ("setup", "initial-setup"),
        ("migration", "upgrade"),
        ("restore", "recovery"),
        ("backup", "recovery"),
    ]
    for token, value in rules:
        if token in r and value not in hints:
            hints.append(value)
    return hints


def kind_hint(rel: str, lang: str) -> str:
    r = rel.lower()
    if (
        r.startswith(".github/workflows/")
        or r.startswith(".github/actions/")
        or rel == ".gitlab-ci.yml"
    ):
        return "ci-pipeline"
    if r.startswith("tests/"):
        return (
            "first-party-acceptance"
            if "integration" in r or "accept" in r
            else "test-fixture"
        )
    if lang == "JavaScript" and (
        r.startswith("operations/") or r.startswith("native/")
    ):
        return "browser-runtime"
    if lang in {"HTML", "CSS"} and (
        r.startswith("operations/") or r.startswith("native/")
    ):
        return "browser-runtime"
    if rel in {".gitignore", ".gitattributes", ".editorconfig", ".sqlfluff"}:
        return "repository-metadata"
    if (
        lang in {"YAML", "Config", "Properties", "Env", "TOML"}
        or "compose" in Path(r).name
    ):
        return "configuration"
    if r.startswith("docs/") or lang == "Markdown":
        return "documentation"
    if "cdc_infrastructure" in r or "preflight" in r:
        return "first-party-orchestrator"
    if any(
        x in r
        for x in ("setup", "migrate", "backup", "restore", "healthcheck")
    ):
        return "first-party-operations"
    if lang in {"Python", "Shell", "SQL"}:
        return "first-party-application"
    return "unknown-review-required"


PUBLIC_DOC_HOSTS = {
    "docs.python.org",
    "docs.docker.com",
    "kafka.apache.org",
    "debezium.io",
    "www.postgresql.org",
    "iceberg.apache.org",
    "trino.io",
    "duckdb.org",
    "docs.influxdata.com",
    "grafana.com",
    "prometheus.io",
    "developers.cloudflare.com",
    "docs.github.com",
    "docs.redpanda.com",
    "docs.risingwave.com",
    "docs.greptime.com",
    "datafusion.apache.org",
    "www.rustfs.com",
    "lakekeeper.io",
}
PUBLIC_GITHUB_ORGS = {
    "actions",
    "apache",
    "cloudflare",
    "debezium",
    "duckdb",
    "google",
    "grafana",
    "greptimeteam",
    "influxdata",
    "lakekeeper",
    "marimo-team",
    "nisshi-io",
    "prometheus",
    "redpanda-data",
    "rilldata",
    "rustfs",
    "seaweedfs",
    "risingwavelabs",
    "astral-sh",
    "renovatebot",
    "aquasecurity",
    "docker",
    "gitleaks",
    "sigstore",
    "anchore",
}
PUBLIC_IMAGES = {
    "chrislusf/seaweedfs",
    "apache/kafka",
    "cloudflare/cloudflared",
    "influxdata/influxdb3-ui",
    "library/eclipse-mosquitto",
    "library/nginx",
    "library/python",
    "library/telegraf",
    "prom/node-exporter",
    "redpandadata/redpanda",
    "rilldata/rill",
    "rustfs/rustfs",
    "timberio/vector",
    "google/cadvisor",
    "marimo-team/marimo",
    "nisshi-io/nisshi",
    "greptime/greptimedb",
    "lakekeeper/catalog",
    "risingwavelabs/risingwave",
    "prom/prometheus",
    "apache/datafusion-ballista-standalone",
    "postgres",
    "telegraf",
}
IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,180}\Z")
SAFE_PATH = re.compile(r"[A-Za-z0-9_./ -]{1,255}\Z")
CONFIG_NAME = re.compile(
    r"(?:^|\.)(?:env|properties|ini|conf|cfg)(?:$|\.)", re.I
)
CONFIG_KEY = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]{0,127})\s*[:=]"
)
PATH_REF = re.compile(
    r"(?<![A-Za-z0-9_./:@-])(?:\./)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*"
    r"\.(?:py|sh|sql|mjs|cjs|js|html|yaml|yml)(?![A-Za-z0-9_.-])"
)
MODULE_REF = re.compile(
    r"\b(?:python[0-9.]*|uv\s+run(?:\s+python)?)\s+-m\s+"
    r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)"
)
IMAGE_SUBSTITUTION = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?::?[-?+][^{}]*)?\}")


def safe_name(value, owners):
    """自リポジトリの所有者名や自由記述を構造フィールドへ入れない。"""
    return (
        isinstance(value, str)
        and IDENTIFIER.fullmatch(value)
        and not any(owner in value.casefold() for owner in owners)
    )


def sanitize_url(raw, owners, repository_prefixes, redactions):
    """外部OSS公式出典だけを残し、クエリ等は値なしで数える。"""
    try:
        parts = urlsplit(raw.rstrip("`),.;]}>"))
        host = parts.hostname
        if not host or parts.username or parts.password:
            redactions["non-public-or-credential-url"] += 1
            return None
        path = parts.path.casefold().removesuffix(".git")
        if any(
            path == prefix or path.startswith(prefix + "/")
            for prefix in repository_prefixes
        ):
            redactions["self-repository-url"] += 1
            return None
        if parts.query:
            redactions["url-query"] += 1
        if parts.fragment:
            redactions["url-fragment"] += 1
        allowed = host in PUBLIC_DOC_HOSTS
        if host == "github.com":
            allowed = path.lstrip("/").split("/", 1)[0] in PUBLIC_GITHUB_ORGS
        if (
            not allowed
            or parts.port not in {None, 443}
            or parts.scheme != "https"
        ):
            redactions["non-allowlisted-host"] += 1
            return None
        if (
            "%" in path
            or "@" in path
            or SECRET_KEY_RE.search(path)
            or any(owner in path for owner in owners)
            or not re.fullmatch(r"/?[A-Za-z0-9_./~+-]*", path)
        ):
            redactions["sensitive-url-path"] += 1
            return None
        # 公式ドメインより下の任意パスは記録しない。
        # 公式GitHub出典は審査済み組織名まで。詳細は人手台帳に記載する。
        scope = (
            "/" + path.lstrip("/").split("/", 1)[0]
            if host == "github.com"
            else ""
        )
        return "https://" + host + scope
    except ValueError:
        redactions["invalid-url"] += 1
        return None


def redact_excerpt(path, text, redactions):
    """本文抜粋を作らず、構成ファイルから安全なキー名だけを抽出する。"""
    if not CONFIG_NAME.search(path.name):
        return []
    result = set()
    for line in text.splitlines():
        if match := CONFIG_KEY.match(line):
            result.add(match[1])
            redactions["config-value-omitted"] += 1
    return sorted(result)


def python_facts(text):
    """インポート候補とmainガードをASTから読む。式やdocstringは出さない。"""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return {"main_guard": False, "parse_error": True}, set()
    imports = set()
    guarded = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.add("." * node.level + node.module)
            if node.level and not node.module:
                imports.update(
                    "." * node.level + alias.name for alias in node.names
                )
        elif isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            test = node.test
            guarded = guarded or (
                len(test.ops) == 1
                and isinstance(test.ops[0], ast.Eq)
                and any(
                    isinstance(x, ast.Name) and x.id == "__name__"
                    for x in [test.left, *test.comparators]
                )
                and any(
                    isinstance(x, ast.Constant) and x.value == "__main__"
                    for x in [test.left, *test.comparators]
                )
            )
    return {"main_guard": guarded}, imports


def parse_yaml_static(text, *, compose=False):
    """安全ローダーを使い、構文・深さ・イベント数の異常は要確認にする。"""
    try:
        import yaml
    except ImportError:
        return None, "pyyaml-not-installed"
    try:
        depth = 0
        for index, event in enumerate(
            yaml.parse(text, Loader=yaml.SafeLoader)
        ):
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
            if isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1
            if index > 80_000 or depth > 60:
                return None, "yaml-complexity-limit"

        class StaticLoader(yaml.SafeLoader):
            """Composeの既知タグだけを、値を実行せず構造として扱う。"""

        if compose:

            def compose_tag(instance, node):
                if isinstance(node, yaml.nodes.MappingNode):
                    result = instance.construct_mapping(node)
                    return {} if node.tag == "!reset" else result
                if isinstance(node, yaml.nodes.SequenceNode):
                    result = instance.construct_sequence(node)
                    return [] if node.tag == "!reset" else result
                if node.tag == "!reset":
                    return None
                return instance.construct_scalar(node)

            StaticLoader.add_constructor("!reset", compose_tag)
            StaticLoader.add_constructor("!override", compose_tag)

        loader = StaticLoader(text)
        try:
            root_node = loader.get_single_node()
            memo = {}
            active = set()

            def budget(node):
                if node is None:
                    return 1
                key = id(node)
                if key in active:
                    raise ValueError("cycle")
                if key not in memo:
                    active.add(key)
                    children = []
                    if isinstance(node, yaml.nodes.MappingNode):
                        direct_keys = set()
                        for left, right in node.value:
                            if isinstance(left, yaml.nodes.ScalarNode):
                                identity = (left.tag, left.value)
                                if identity in direct_keys:
                                    raise ValueError("duplicate key")
                                direct_keys.add(identity)
                            children.extend((left, right))
                    elif isinstance(node, yaml.nodes.SequenceNode):
                        children = node.value
                    cost = 1
                    for child in children:
                        cost += budget(child)
                        if cost > 160_000:
                            raise ValueError("alias complexity")
                    memo[key] = cost
                    active.remove(key)
                return memo[key]

            budget(root_node)
            data = loader.construct_document(root_node) if root_node else None
        finally:
            loader.dispose()
    except (
        yaml.YAMLError,
        ValueError,
        OverflowError,
        RecursionError,
        TypeError,
    ):
        return None, "yaml-parse-failed"
    if not isinstance(data, dict):
        return None, "yaml-root-not-object"
    return data, None


def image_shape(value, owners, redactions):
    """外部公式イメージまたは変数名だけを取り出し、既定値や理由は出さない。"""
    if not isinstance(value, str):
        return None
    if IMAGE_SUBSTITUTION.search(value):
        variables = {
            name
            for name in IMAGE_SUBSTITUTION.findall(value)
            if safe_name(name, owners)
        }
        return {"kind": "variable", "variables": sorted(variables)}
    image_repo = value.split("@", 1)[0].split(":", 1)[0]
    if image_repo.startswith(("docker.io/", "ghcr.io/", "quay.io/")):
        image_repo = image_repo.split("/", 1)[1]
    if (
        image_repo not in PUBLIC_IMAGES
        or any(owner in value.casefold() for owner in owners)
        or not re.fullmatch(
            r"[a-z0-9./_-]+(?::[A-Za-z0-9._-]+)?(?:@sha256:[0-9a-f]{64})?",
            value,
        )
    ):
        redactions["image-value-omitted"] += 1
        return {"kind": "review-required"}
    return {"kind": "external", "reference": value}


def scalar_text(value):
    """候補検出用の直接文字列だけを返す。入れ子や循環をたどらない。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(item for item in value if isinstance(item, str))
    return ""


def shape(value):
    """自由な構成値を保存せず、宣言構造だけを記録する。"""
    if isinstance(value, list):
        return {"form": "list", "count": len(value)}
    if isinstance(value, dict):
        return {"form": "mapping", "count": len(value)}
    if isinstance(value, str):
        return {"form": "string"}
    return {"form": "not-set" if value is None else "other"}


def compose_facts(path, contents, owners, redactions):
    """Composeサービスの構造と、コマンドからの追跡済み候補を作る。"""
    data, error = parse_yaml_static(contents, compose=True)
    result = {"is_compose_candidate": True}
    references = []
    if error or not isinstance(data.get("services"), dict):
        return {
            **result,
            "parse_status": error or "services-not-object",
            "needs_review": True,
        }, references
    rows = []
    for name, cfg in data["services"].items():
        if not safe_name(name, owners) or not isinstance(cfg, dict):
            redactions["compose-invalid-or-private-identifier"] += 1
            result["needs_review"] = True
            continue
        build = cfg.get("build")
        health = cfg.get("healthcheck")
        for field in ("command", "entrypoint"):
            references.append(
                (scalar_text(cfg.get(field)), f"compose-{field}")
            )
        if isinstance(health, dict):
            references.append(
                (scalar_text(health.get("test")), "compose-healthcheck")
            )
        if isinstance(build, dict):
            references.append(
                (scalar_text(build.get("dockerfile")), "compose-build")
            )
        profiles = cfg.get("profiles")
        rows.append(
            {
                "name": name,
                "image": image_shape(cfg.get("image"), owners, redactions),
                "has_build": "build" in cfg,
                "build": shape(build),
                "profiles": [x for x in profiles if safe_name(x, owners)]
                if isinstance(profiles, list)
                else [],
                "command_present": "command" in cfg,
                "command": shape(cfg.get("command")),
                "entrypoint_present": "entrypoint" in cfg,
                "entrypoint": shape(cfg.get("entrypoint")),
                "healthcheck_present": "healthcheck" in cfg,
                "healthcheck": shape(health),
                "ports_present": bool(cfg.get("ports")),
                "ports": shape(cfg.get("ports")),
                "volumes_present": bool(cfg.get("volumes")),
                "volumes": shape(cfg.get("volumes")),
            }
        )
    return {**result, "parse_status": "ok", "services": rows}, references


def workflow_facts(path, contents, owners, redactions):
    """GitHub Actionsのジョブ、許可済みのuses、run数を構造から収集する。"""
    data, error = parse_yaml_static(contents)
    references = []
    if error or not isinstance(data.get("jobs"), dict):
        return {
            "parse_status": error or "jobs-not-object",
            "needs_review": True,
        }, references
    rows = []
    for name, job in data["jobs"].items():
        if not safe_name(name, owners) or not isinstance(job, dict):
            redactions["workflow-invalid-or-private-identifier"] += 1
            continue
        uses, run_steps = [], 0
        steps = job.get("steps", [])
        entries = [job, *(steps if isinstance(steps, list) else [])]
        omitted = 0
        for step in entries:
            if not isinstance(step, dict):
                continue
            ref = step.get("uses")
            if isinstance(ref, str):
                if (
                    re.fullmatch(r"[A-Za-z0-9_./-]+@[A-Za-z0-9_./-]+", ref)
                    and ref.split("/", 1)[0].casefold() in PUBLIC_GITHUB_ORGS
                    and not any(owner in ref.casefold() for owner in owners)
                ):
                    uses.append(ref)
                elif ref.startswith("./"):
                    references.append((ref + "/action.yml", "workflow-uses"))
                else:
                    omitted += 1
                    redactions["workflow-uses-omitted"] += 1
            if isinstance(step.get("run"), str):
                run_steps += 1
                references.append((step["run"], "workflow-run"))
        rows.append(
            {
                "job": name,
                "uses": sorted(set(uses)),
                "uses_omitted": omitted,
                "run_steps": run_steps,
            }
        )
    return {"parse_status": "ok", "jobs": rows}, references


def resolve_candidate(source, candidate, paths):
    """候補文字列そのものではなく、解決できた追跡済みパスだけを出す。"""
    if not candidate or candidate.startswith(("/", "~")):
        return []
    possibilities = {
        posixpath.normpath(candidate),
        posixpath.normpath(
            posixpath.join(posixpath.dirname(source), candidate)
        ),
    }
    known = possibilities & paths
    if known:
        return sorted(known)
    if "/" not in candidate:
        matches = [path for path in paths if Path(path).name == candidate]
        if len(matches) == 1:
            return matches
    return []


def resolve_module(source, module, paths):
    """Pythonの絶対・相対モジュールを追跡済み候補に対応付ける。"""
    if module.startswith("."):
        level = len(module) - len(module.lstrip("."))
        base = Path(source).parent
        for _ in range(level - 1):
            base = base.parent
        module_path = (base / module.lstrip(".").replace(".", "/")).as_posix()
    else:
        module_path = module.replace(".", "/")
    found = set()
    for suffix in (".py", "/__init__.py"):
        found.update(resolve_candidate(source, module_path + suffix, paths))
    return found


def references(text, source, mechanism, paths):
    """静的な呼出文字列から、一致する追跡済みパスのみを返す。"""
    found = set()
    for match in PATH_REF.finditer(text):
        found.update(resolve_candidate(source, match[0], paths))
    for match in MODULE_REF.finditer(text):
        found.update(resolve_module(source, match[1], paths))
    # Dockerfile COPY がディレクトリや別のDockerfileを参照することもある。
    if mechanism in {"docker-copy", "compose-build", "workflow-uses"}:
        for token in re.findall(
            r"(?:\./)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", text
        ):
            found.update(resolve_candidate(source, token, paths))
    return {
        (source, target, mechanism) for target in found if source != target
    }


def file_record(rel, mode, data, owners, prefixes, redactions, paths):
    """添付版の資産レコードを、自由記述を含まない静的証跡に絞る。"""
    path = Path(rel)
    lang = "Env" if path.name.startswith(".env") else language(path)
    kind = {"120000": "symlink", "160000": "gitlink"}.get(mode, "blob")
    record = {
        "asset_id": f"file:{rel}",
        "path": rel,
        "language_or_format": lang,
        "git_object_kind": kind,
        "posix_executable": mode == "100755",
        "auto_asset_kind": kind_hint(rel, lang),
        "auto_lifecycle_scope": scope_hints(rel),
        "review_status": "auto-collected",
    }
    calls = set()
    if kind != "blob" or data is None:
        reason = (
            "tracked-link-omitted"
            if kind != "blob"
            else (
                "sensitive-path-omitted"
                if SECRET_PATH_RE.search(rel)
                else "blob-unavailable"
            )
        )
        redactions[reason] += 1
        record["content_status"] = reason
        return record, calls
    record["bytes"] = len(data)
    if b"\x00" in data:
        record["content_status"] = "binary"
        return record, calls
    try:
        contents = data.decode("utf-8")
    except UnicodeDecodeError:
        record["content_status"] = "not-utf8"
        return record, calls

    record["content_status"] = "parsed"
    # URL候補は構成ファイルを含め、本文の値として保存しない。
    urls = {
        item
        for raw in URL_RE.findall(contents)
        if (item := sanitize_url(raw, owners, prefixes, redactions))
    }
    config = CONFIG_NAME.search(path.name)
    if config:
        record["config_key_names"] = [
            key
            for key in redact_excerpt(path, contents, redactions)
            if safe_name(key, owners)
        ]
        return record, calls
    record["line_count"] = len(contents.splitlines())
    record["public_url_candidates"] = sorted(urls)[:100]

    extra = []
    if lang == "Python":
        record["python"], modules = python_facts(contents)
        for module in modules:
            calls.update(
                (rel, target, "python-import")
                for target in resolve_module(rel, module, paths)
                if rel != target
            )
        # ASTから検出したシェル／subprocess候補に限定して追跡パスへ対応付ける。
        if not record["python"].get("parse_error"):
            for node in ast.walk(ast.parse(contents)):
                if (
                    isinstance(node, ast.Call)
                    and node.args
                    and isinstance(node.func, (ast.Name, ast.Attribute))
                ):
                    name = (
                        node.func.id
                        if isinstance(node.func, ast.Name)
                        else node.func.attr
                    )
                    if name in {"run", "Popen", "check_call", "check_output"}:
                        arg = node.args[0]
                        items = (
                            arg.elts
                            if isinstance(arg, (ast.List, ast.Tuple))
                            else [arg]
                        )
                        extra.append(
                            (
                                " ".join(
                                    x.value
                                    for x in items
                                    if isinstance(x, ast.Constant)
                                    and isinstance(x.value, str)
                                ),
                                "python-subprocess",
                            )
                        )
    elif lang == "Shell":
        extra.append(
            (
                "\n".join(
                    line
                    for line in contents.splitlines()
                    if not line.lstrip().startswith("#")
                ),
                "shell-command",
            )
        )
    elif lang == "JavaScript":
        extra.extend(
            (imp, "javascript-import")
            for imp in JS_IMPORT_RE.findall(contents)
        )
    elif lang == "HTML":
        extra.extend(
            (imp, "html-script") for imp in HTML_SCRIPT_RE.findall(contents)
        )
    elif lang == "Dockerfile":
        for instruction, line in re.findall(
            r"(?im)^\s*(ENTRYPOINT|CMD|COPY)\s+(.+(?:\\\r?\n.*)*)",
            contents.replace("\\\n", " "),
        ):
            extra.append((line, f"docker-{instruction.lower()}"))
    if lang == "YAML" and re.fullmatch(
        r"(?:docker-)?compose(?:[.-][^.]+)*\.ya?ml", path.name
    ):
        record["compose"], ref = compose_facts(
            path, contents, owners, redactions
        )
        extra.extend(ref)
    if lang == "YAML" and rel.startswith(".github/workflows/"):
        record["workflow"], ref = workflow_facts(
            path, contents, owners, redactions
        )
        extra.extend(ref)
    for payload, mechanism in extra:
        calls.update(references(payload, rel, mechanism, paths))
    return record, calls


def reverse_references(records, edges):
    """自動候補と確認済み関係を明確に分離する。空リストを孤立と扱わない。"""
    called_by = defaultdict(set)
    calls = defaultdict(set)
    for source, target, _ in edges:
        called_by[target].add(source)
        calls[source].add(target)
    for record in records:
        path = record["path"]
        record["auto_called_by"] = sorted(called_by[path])
        record["auto_calls"] = sorted(calls[path])
        record["reviewed_called_by"] = []
        record["reviewed_calls"] = []


def summary(records: list[dict[str, Any]]) -> dict[str, int]:
    compose_files = [
        r for r in records if r.get("compose", {}).get("is_compose_candidate")
    ]
    compose_services = [
        s
        for r in compose_files
        for s in r.get("compose", {}).get("services", [])
    ]
    workflow_jobs = [
        j for r in records for j in r.get("workflow", {}).get("jobs", [])
    ]
    return {
        "tracked_files": len(records),
        "posix_executable_files": sum(
            bool(r["posix_executable"]) for r in records
        ),
        "python_files": sum(
            r["language_or_format"] == "Python" for r in records
        ),
        "shell_files": sum(
            r["language_or_format"] == "Shell" for r in records
        ),
        "sql_files": sum(r["language_or_format"] == "SQL" for r in records),
        "browser_javascript_files": sum(
            r["language_or_format"] == "JavaScript" for r in records
        ),
        "detected_python_entrypoints": sum(
            bool(r.get("python", {}).get("main_guard")) for r in records
        ),
        "compose_files": len(compose_files),
        "compose_services": len(compose_services),
        "compose_build_services": sum(
            bool(s.get("has_build")) for s in compose_services
        ),
        "workflow_jobs": len(workflow_jobs),
        "needs_human_review": sum(
            r["auto_asset_kind"] == "unknown-review-required" for r in records
        ),
    }


def main() -> int:
    """固定したGitコミットの証跡を、一時ファイルを経由してJSON出力する。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument(
        "--output",
        type=Path,
        default=Path("repository-inventory-evidence.json"),
    )
    ap.add_argument(
        "--allow-dirty",
        action="store_true",
        help="調査用。dirtyは記録するが読む内容はHEADに限定する",
    )
    args = ap.parse_args()

    root = args.root.resolve()
    if not (root / ".git").exists():
        raise SystemExit("ROOT_IS_NOT_GIT_REPOSITORY")
    head = run_git(root, "rev-parse", "HEAD").strip()
    dirty = dirty_tree(root)
    if dirty and not args.allow_dirty:
        raise SystemExit("REPOSITORY_MUST_BE_CLEAN")

    owners, prefixes = repository_identity(root)
    redactions = defaultdict(int)
    tracked = []
    entries = tracked_files(root, head)
    for rel, mode, oid in entries:
        if (
            not SAFE_PATH.fullmatch(rel)
            or any(part in {"..", ".git"} for part in Path(rel).parts)
            or any(owner in rel.casefold() for owner in owners)
        ):
            redactions["private-or-unsupported-tracked-path"] += 1
            continue
        tracked.append((rel, mode, oid))

    paths = {rel for rel, _, _ in tracked}
    blobs = git_blobs(root, tracked, redactions)
    records = []
    edges = set()
    for rel, mode, oid in tracked:
        record, calls = file_record(
            rel, mode, blobs.get(oid), owners, prefixes, redactions, paths
        )
        records.append(record)
        edges.update(calls)
    reverse_references(records, edges)
    totals = summary(records)
    totals["tracked_files"] = len(entries)
    totals["published_file_records"] = len(records)
    totals["needs_human_review"] = sum(
        record["posix_executable"]
        or record["language_or_format"]
        in {"Python", "Shell", "SQL", "JavaScript", "Dockerfile"}
        or "compose" in record
        or "workflow" in record
        or record["auto_asset_kind"] == "unknown-review-required"
        for record in records
    )
    if run_git(root, "rev-parse", "HEAD").strip() != head:
        raise SystemExit("REPOSITORY_REVISION_CHANGED")
    if not args.allow_dirty and dirty_tree(root):
        raise SystemExit("REPOSITORY_MUST_BE_CLEAN")

    evidence = {
        "schema_version": 1,
        "source_commit": head,
        "dirty": dirty,
        "repository": {"head": head, "dirty": dirty},
        "collection_policy": {
            "reads": "git-commit-regular-blobs",
            "executes_repository_code": False,
            "uses_network": False,
            "uses_docker": False,
            "includes_secret_values": False,
            "includes_repository_remote_urls": False,
            "includes_internal_hosts": False,
            "classification_is_final": False,
            "includes_text_excerpts": False,
        },
        "redaction_summary": dict(sorted(redactions.items())),
        "summary": totals,
        "assets": records,
        "candidate_calls": [
            {"source": a, "target": b, "mechanism": c}
            for a, b, c in sorted(edges)
        ],
    }

    output = args.output if args.output.is_absolute() else root / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=".inventory-",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(evidence, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print("REPOSITORY_INVENTORY_COMPLETE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
