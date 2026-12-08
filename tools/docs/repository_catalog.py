#!/usr/bin/env python3
"""追跡済みの静的証跡から台帳を構成・検証し、人向けMarkdownを同期する。"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from documentation import load_index, purpose_block

CATALOG_PATH = "docs/architecture/REPOSITORY-SOFTWARE-CATALOG.md"
DOC_METADATA = {
    "path": CATALOG_PATH,
    "title": "リポジトリのソフトウェア・スクリプト資産台帳",
    "purpose": "責務・由来・配備境界・未確認箇所を静的証跡からたどる。",
    "audience": ["開発・設計担当", "基盤構築担当", "運用担当"],
    "when_to_use": "構成変更、依存更新、初回の資産確認を行うとき。",
    "category": "06 開発・レビュー",
    "prerequisites": ["docs/architecture/ARCHITECTURE.md"],
    "next": ["docs/operations/OPERATIONS.md"],
    "status": "reference",
}
SCHEMA_VERSION = 1
PENDING = "一次資料で要確認"
ARCH = "docs/architecture/ARCHITECTURE.md"
OPS = "docs/operations/OPERATIONS.md"
REF = "docs/reference/REFERENCES.md"
EVAL = "docs/testing/EVALUATION.md"
TELE = "docs/operations/TELEMETRY.md"
UI = "docs/testing/DUCKDB-OFFICIAL-UI.md"
CDC = "docs/testing/CDC-CI.md"
SCOPES = {
    "production-candidate",
    "standard-runtime",
    "cdc-runtime",
    "operations",
    "initial-setup",
    "upgrade",
    "recovery",
    "acceptance",
    "ci-only",
    "isolated-poc",
    "comparative-evaluation",
    "demo-only",
    "legacy-compatibility",
    "development-only",
    "generated-only",
    "deprecated",
}
SCOPE_ALIAS = {
    "repository": "development-only",
    "standard": "standard-runtime",
    "cdc": "cdc-runtime",
    "ci": "ci-only",
    "monitoring": "operations",
    "fixed-demo": "demo-only",
    "legacy": "legacy-compatibility",
}
KINDS = {
    "external-oss-component",
    "first-party-application",
    "first-party-orchestrator",
    "first-party-data-processing",
    "first-party-operations",
    "first-party-acceptance",
    "oss-wrapper",
    "upstream-derived",
    "vendored-third-party",
    "configuration",
    "ci-pipeline",
    "generated-artifact",
    "documentation",
    "test-fixture",
    "browser-runtime",
    "repository-metadata",
    "unknown-review-required",
}
KIND_ALIAS = {
    "application": "first-party-application",
    "orchestration-wrapper": "first-party-orchestrator",
    "data-processing": "first-party-data-processing",
    "operation": "first-party-operations",
    "compose": "configuration",
    "compose-service": "configuration",
    "container-build": "configuration",
    "workflow": "ci-pipeline",
    "workflow-job": "ci-pipeline",
    "test": "first-party-acceptance",
    "fixture": "test-fixture",
    "generator": "first-party-operations",
    "dependency-lock": "repository-metadata",
    "contract": "configuration",
    "upstream-product": "external-oss-component",
    "other": "unknown-review-required",
}
STATUSES = {
    "active",
    "experimental",
    "retained-for-evaluation",
    "legacy",
    "deprecated",
    "generated",
    "needs-review",
}
ORIGINS = {
    "first-party",
    "upstream",
    "upstream-modified",
    "vendored",
    "generated",
    "unknown-review-required",
}
EFFECTS = {"none", "read-only", "additive", "mutating", "destructive-capable"}
REVIEW = {"auto-collected", "human-reviewed", "needs-review"}
ASSET_REQUIRED = {
    "asset_id",
    "path",
    "display_name",
    "asset_kind",
    "record_type",
    "origin",
    "language_or_format",
    "license",
    "lifecycle_scope",
    "status",
    "primary_responsibility",
    "runtime_location",
    "side_effects",
    "secret_access",
    "network_access",
    "fail_closed",
    "owner_role",
    "change_risk",
    "last_reviewed_commit",
    "review_status",
    "entrypoints",
    "auto_called_by",
    "reviewed_called_by",
    "auto_calls",
    "reviewed_calls",
    "inputs",
    "outputs",
    "destructive_operations",
    "privilege_boundary",
    "tests_evidence",
    "replacement_candidate",
    "known_limitations",
    "dependencies",
}
PUBLISHED = (
    "ソース公開と配備権限は別。実際の運用アカウント・ACLは配備側で確認する。"
)
UNEXECUTED = "今回の静的台帳で、対象サービスやスクリプトは実行していない。"

# 公開の静的参照と初期分類候補。依存検出・人手承認とは別に保つ。
NOTES = json.loads(
    Path(__file__)
    .with_name("repository-catalog-notes.json")
    .read_text(encoding="utf-8")
)
FAMILIES = NOTES["families"]
DEFAULT_FAMILY = NOTES["default_family"]
DETAILS = NOTES["details"]
PRODUCTS = NOTES["products"]
COMPARISONS = NOTES["comparisons"]
PRODUCT_LINKS = NOTES["product_links"]
EVAL_RESOURCES = NOTES["eval_resources"]
VERSION_NOTES = NOTES["version_notes"]
SERVICE_PRODUCTS = NOTES["service_products"]
COMPOSE_APP_REFS = NOTES["compose_app_refs"]
GENERATED = NOTES["generated"]
LEGACY = NOTES["legacy"]
DERIVED = NOTES["derived"]
SENSITIVE = re.compile(
    r"(secret|credential|private|password|token|auth|\.env)", re.I
)
HIGH_RISK = re.compile(
    r"(^|/)(backup|restore|recover|recovery|cleanup|retention|"
    r"cdc_infrastructure|private-files|private_files|"
    r"initialize|sqlserver_batch)",
    re.I,
)
EXEC_KINDS = {
    "application",
    "orchestration-wrapper",
    "data-processing",
    "operation",
    "test",
    "generator",
    "container-build",
    "workflow",
    "workflow-job",
    "compose-service",
}
PRIVATE_TEXT = re.compile(
    r"(?i)(?:https?://[^\s<>\"']*[?#]|https?://[^\s<>\"']+@|"
    r"(?:^|[\s\"'=])(?:/home/|/Users/|[A-Z]:[\\/]Users[\\/])|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b)"
)
SAFE_PATH = re.compile(r"^[\w.][\w./ +()@-]*$", re.ASCII)
GIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def safe_identifier(path: Any) -> bool:
    """台帳のパスは、追跡済みのリポジトリ相対パスとしてのみ受ける。"""
    return (
        isinstance(path, str)
        and bool(SAFE_PATH.fullmatch(path))
        and not any(part in {"", ".", ".."} for part in path.split("/"))
    )


def asset_kind(path: str, record: dict[str, Any]) -> str:
    """自動形式と把握済みの責務から、レビュー前の分類候補を返す。"""
    name = Path(path).name.lower()
    suffix = Path(path).suffix.lower()
    if path in DERIVED:
        return "documentation"
    if (
        path in GENERATED
        or path.startswith("docs/native/images/")
        and suffix in {".png", ".svg"}
    ):
        return "generated-artifact"
    if name.endswith((".lock", ".lock.json")):
        return "dependency-lock"
    if path.startswith(".github/workflows/"):
        return "workflow"
    if "compose" in name and suffix in {".yml", ".yaml"}:
        return "compose"
    if "dockerfile" in name:
        return "container-build"
    if path.startswith("contracts/") or name.endswith(".schema.json"):
        return "contract"
    if suffix == ".md":
        return "documentation"
    if path.startswith("tests/") and suffix in {
        ".py",
        ".sh",
        ".sql",
        ".mjs",
        ".js",
    }:
        return "test"
    if path.startswith("tests/"):
        return "fixture"
    if suffix == ".sql":
        return "data-processing"
    if (
        path.startswith("scripts/cdc_")
        or path.startswith("infra/cdc/")
        and suffix == ".py"
    ):
        return "orchestration-wrapper"
    if (
        path.startswith("setup/")
        and suffix == ".py"
        or path.startswith("operations/backup/")
    ):
        return "operation"
    if (
        path
        in {
            "tools/docs/export-docs.py",
            "samples/generate-demo.py",
            "scripts/collect_repository_inventory.py",
        }
        or "fixture.py" in path
    ):
        return "generator"
    if suffix in {".py", ".sh", ".js", ".mjs"} or record.get(
        "posix_executable"
    ):
        return "application"
    if suffix in {
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".jsonl",
        ".ini",
        ".conf",
        ".cfg",
        ".properties",
        ".example",
        ".service",
        ".pem",
        ".in",
        ".txt",
        ".css",
        ".html",
    } or name.startswith("."):
        return "configuration"
    return "other"


def common(
    asset_id: str,
    path: str,
    display: str,
    kind: str,
    origin: str,
    language: str,
    scope: tuple[str, ...],
    owner: str,
    detail: str,
    runtime: str,
    risk: str,
    source: str,
    effect: str | None = None,
) -> dict[str, Any]:
    """証明されていない性質を偽の否定で埋めない初期レコードを作る。"""
    scope_values = list(dict.fromkeys(SCOPE_ALIAS.get(k, k) for k in scope))
    classification = KIND_ALIAS.get(kind, kind)
    status = "needs-review"
    if origin == "vendored":
        classification = "vendored-third-party"
    if "comparative-evaluation" in scope_values:
        status = "retained-for-evaluation"
    elif "isolated-poc" in scope_values:
        status = "experimental"
    if "legacy-compatibility" in scope_values:
        status = "legacy"
    if kind == "generated-artifact":
        status = "generated"
        scope_values.append("generated-only")
    return {
        "asset_id": asset_id,
        "path": path,
        "display_name": display,
        "asset_kind": classification,
        "record_type": kind,
        "origin": origin,
        "language_or_format": language,
        "license": PENDING,
        "lifecycle_scope": scope_values,
        "status": status,
        "primary_responsibility": detail,
        "non_responsibilities": [
            "この台帳から配備承認・本番稼働・削除可否を判定しない。"
        ],
        "runtime_location": runtime,
        "side_effects": effect,
        "secret_access": "needs-review",
        "network_access": "needs-review",
        "fail_closed": None,
        "owner_role": owner,
        "change_risk": risk,
        "last_reviewed_commit": None,
        "review_status": "needs-review",
        "entrypoints": [],
        "auto_called_by": [],
        "reviewed_called_by": [],
        "auto_calls": [],
        "reviewed_calls": [],
        "inputs": [],
        "outputs": [],
        "destructive_operations": [],
        "privilege_boundary": PUBLISHED,
        "tests_evidence": [source],
        "replacement_candidate": [],
        "dependencies": [],
        "known_limitations": [
            UNEXECUTED,
            "担当・権限・作用・ライセンスの初回人手確認は未完了。",
        ],
    }


def classify_file(record: dict[str, Any]) -> dict[str, Any]:
    """追跡済み1パスを、機械判定と出典付きのレビュー候補に変換する。"""
    path = record["path"]
    family = next(
        (item for item in FAMILIES if path.startswith(item[0])), DEFAULT_FAMILY
    )
    _, scope, owner, detail, runtime, risk, source = family
    kind = asset_kind(path, record)
    origin = (
        "first-party"
        if family != DEFAULT_FAMILY
        else "unknown-review-required"
    )
    if kind == "generated-artifact":
        origin = "generated"
    if path in DERIVED:
        origin = "vendored"
    if path in LEGACY:
        scope = ("fixed-demo", "legacy", "cdc")
        detail = "旧固定デモの互換マッピング。通常取込の既定値にしない。"
    if path.startswith("compose.cdc."):
        scope, runtime, risk = (
            ("cdc", "operations"),
            "明示選択した専用CDCプロジェクト",
            "high",
        )
    if path == "compose.yaml":
        scope, runtime, risk = ("standard",), "標準スタック", "high"
    if path.startswith("tests/compose/compose.evaluation"):
        scope = ("ci", "comparative-evaluation", "isolated-poc")
    if path.startswith("infra/duckdb-ui/") or "compose.duckdb-ui" in path:
        scope, source = ("isolated-poc", "comparative-evaluation"), UI
    effect = (
        "none"
        if kind
        in {
            "documentation",
            "contract",
            "dependency-lock",
            "generated-artifact",
            "configuration",
        }
        else None
    )
    if path in DETAILS:
        detail, effect, source = DETAILS[path]
    if effect == "destructive-capable" or HIGH_RISK.search(path):
        risk = "high"
    language = str(
        record.get("language_or_format")
        or record.get("language")
        or Path(path).suffix.lstrip(".")
        or "text"
    )
    a = common(
        f"file:{path}",
        path,
        Path(path).name,
        kind,
        origin,
        language,
        scope,
        owner,
        detail,
        runtime,
        risk,
        source,
        effect,
    )
    a["source_ref"] = f"tracked:{path}"
    if path in {
        "scripts/cdc_infrastructure.py",
        "scripts/cdc_infrastructure_images.py",
        "scripts/cdc_infrastructure_local.py",
        "operations/backup/backup-native.py",
    }:
        a["privilege_boundary"] = (
            "Docker操作を行うため、隔離環境と操作者の権限を確認する。"
        )
        a["high_privilege_candidate"] = True
        a["runbook"] = source
        a["secret_access"] = "indirect-operation-boundary-needs-review"
        a["network_access"] = "compose-or-container-network-needs-review"
    if path in {
        "setup/initialize_platform.py",
        "setup/initialize_tools.py",
    }:
        a["secret_access"] = "generates-local-private-config"
        a["privilege_boundary"] = (
            "設定の所有者と保存先を確認し、既存の秘密設定を取り込まない。"
        )
    if path in DERIVED:
        a.update(
            upstream_project="Apache Iceberg",
            license="Apache-2.0（同梱LICENSE・NOTICE）",
        )
    if a["record_type"] == "application" and path.endswith((".js", ".mjs")):
        a["asset_kind"] = "browser-runtime"
    if path.startswith("setup/"):
        a["lifecycle_scope"].append("initial-setup")
    if path.startswith("operations/backup/"):
        a["lifecycle_scope"].append("recovery")
    if a["record_type"] == "test":
        a["lifecycle_scope"].append("acceptance")
    if SENSITIVE.search(path):
        a["secret_access"] = "possible-needs-review"
        a["known_limitations"].append(
            "機微なパス情報のため、本文・設定値を引用しない。"
        )
    if effect == "destructive-capable":
        a["destructive_operations"] = [
            "対象の識別・削除条件を参照手順で確認する。"
        ]
        a["runbook"] = source
    if record.get("posix_executable"):
        a["entrypoints"].append(
            "POSIX実行ビットあり（実行起点とは同義でない）"
        )
    if (record.get("python") or {}).get("main_guard") or record.get(
        "detected_python_entrypoint"
    ):
        a["entrypoints"].append("Pythonの静的mainガード")
    return a


def _structured(record: dict[str, Any], label: str) -> list[dict[str, Any]]:
    """証跡の指定された構造だけを使い、欠けた情報を推測しない。"""
    item = record.get(label) or {}
    return (
        item.get("services" if label == "compose" else "jobs", [])
        if isinstance(item, dict)
        else []
    )


def add_records(
    files: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """ComposeサービスとCIジョブを、元ファイルとは別の単位として登録する。"""
    result = []
    gaps = []
    for f in files:
        p = f["path"]
        parent = classify_file(f)
        for label, kind in (
            ("compose", "compose-service"),
            ("workflow", "workflow-job"),
        ):
            source = f.get(label) or {}
            status = source.get("parse_status", "")
            if (
                source.get("is_compose_candidate")
                or label == "workflow"
                and p.startswith(".github/workflows/")
            ) and not _structured(f, label):
                gaps.append(f"{p}: 構造未確認（{status or '機械判定なし'}）")
            for entry in _structured(f, label):
                name = entry.get("name") or entry.get("job") or entry.get("id")
                if not isinstance(name, str) or not re.fullmatch(
                    r"[A-Za-z0-9_.-]+", name
                ):
                    raise ValueError(f"構造証跡の識別子不正: {p}")
                a = common(
                    f"{kind}:{p}#{name}",
                    p,
                    name,
                    kind,
                    "first-party",
                    "compose" if label == "compose" else "github-actions",
                    tuple(parent["lifecycle_scope"]),
                    parent["owner_role"],
                    (
                        "Compose内のサービス定義。別の上書き構成や起動実績とは区別する。"
                        if label == "compose"
                        else "このワークフローのジョブ。"
                        "条件・権限・実行実績は別に確認する。"
                    ),
                    parent["runtime_location"],
                    parent["change_risk"],
                    p,
                )
                a["dependencies"] = [parent["asset_id"]]
                allowed = (
                    (
                        "image",
                        "build",
                        "has_build",
                        "profiles",
                        "command_present",
                        "entrypoint_present",
                        "healthcheck_present",
                        "ports_present",
                        "volumes_present",
                        "ports",
                        "volumes",
                        "network_mode",
                        "networks",
                    )
                    if label == "compose"
                    else ("uses", "run_steps")
                )
                a["observed"] = {k: entry[k] for k in allowed if k in entry}
                # コマンド・引数・設定値は別の証跡を参照。台帳に複製しない。
                if label == "compose" and isinstance(
                    a["observed"].get("build"), dict
                ):
                    a["observed"]["build"] = True
                result.append(a)
    return result, sorted(set(gaps))


def product_record(
    item: tuple,
    services: list[dict[str, Any]],
    asset_index: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """製品をラッパー・設定・配備と分離し、外部の採用可否を推定しない。"""
    key, name, url, license_name, source, scope, use, patterns = item
    matched = []
    refs = {
        f"file:{p}"
        for p in PRODUCT_LINKS.get(key, ())
        if f"file:{p}" in asset_index
    }
    for s in services:
        if s["record_type"] != "compose-service":
            continue
        image = s["observed"].get("image")
        image_text = str(image or "")
        if any(token in image_text for token in patterns) or (
            SERVICE_PRODUCTS.get(s["display_name"]) == key
            and (
                s["display_name"] != "engine"
                or s["path"].endswith("compose.duckdb-ui.yaml")
            )
        ):
            match = {
                "asset_id": s["asset_id"],
                "compose": s["path"],
                "service": s["display_name"],
                **s["observed"],
            }
            if isinstance(image, dict) and image.get("kind") == "external":
                image_ref = image.get("reference", "")
                source_tag, _, digest = image_ref.partition("@")
                tag_part = source_tag.rsplit("/", 1)[-1]
                match["tag"] = (
                    tag_part.split(":", 1)[1] if ":" in tag_part else None
                )
                match["digest"] = digest or None
            matched.append(match)
            refs.add(s["asset_id"])
    a = common(
        f"product:{key}",
        source,
        name,
        "upstream-product",
        "upstream",
        "外部ソフトウェア",
        scope,
        "各構成の依存管理・ライセンス確認担当（候補）",
        use,
        "参照先の選択構成のみ",
        "high",
        source,
    )
    a.update(
        status_note="用途と参照版を記録・運用採用の人手確認待ち",
        license=license_name,
        upstream_project=name,
        official_source=url,
        version_evidence=matched,
        pinned_version_note=VERSION_NOTES.get(key),
        dependency_source_refs=sorted(refs),
        image_pinning=(
            "Compose証跡にある参照・digestを列挙。採用版と配布条件は"
            "Dockerfile・ロックと参照先を確認。"
        ),
        configuration_boundary=(
            "Compose・Dockerfile・ロック・配備設定は区別する。"
            "環境変数の値は転載しない。"
        ),
        supply_chain="上流配布元と同梱ライセンス、固定版・digest、既存の供給網検査を更新単位で照合する。",
        upgrade_rollback="同じ入力・構成で候補版を隔離比較。保存ありの場合は更新前に復元手順・版互換性を確認する。",
    )
    if key in {"redpanda", "sql-server", "influx-explorer"}:
        # 外部製品であることとOSSであることは同義ではない。
        a["asset_kind"] = "unknown-review-required"
        a["status_note"] = "非OSSの外部製品として区別し、配布条件の確認待ち。"
    if key in COMPARISONS:
        purpose, peer, boundary, result, recheck = COMPARISONS[key]
        volumes, ports = EVAL_RESOURCES.get(key, (None, None))
        a.update(
            comparison_purpose=purpose,
            comparison_target=peer,
            standard_cdc_dependency=boundary,
            synthetic_data_only=True,
            resource_notes={
                "volume_names": volumes,
                "published_port_defaults": ports,
            },
            persistent_volumes=[
                {
                    "compose": s["compose"],
                    "service": s["service"],
                    "layout": s.get("volumes"),
                    "declared": s.get("volumes_present"),
                }
                for s in matched
            ],
            published_ports=[
                {
                    "compose": s["compose"],
                    "service": s["service"],
                    "layout": s.get("ports"),
                    "declared": s.get("ports_present"),
                }
                for s in matched
            ],
            network_boundary=boundary,
            adoption_decision="標準への採用は未決定。参照した試験の記録であり今回の実行結果ではない。",
            evaluation_result=result,
            retention_reason="比較条件と合成受入を後から再現するため。",
            removal_condition="比較の必要性がなく、参照・受入・移行先を人手で確認し承認された場合。",
            re_evaluation_condition=recheck,
        )
    return a


def telemetry_record() -> dict[str, Any]:
    """複数製品を束ねる合成テレメトリを固有オーケストレーションとして残す。"""
    a = common(
        "bundle:telemetry",
        "tests/compose/compose.telemetry.yaml",
        "設備テレメトリの隔離受入",
        "orchestration-wrapper",
        "first-party",
        "Compose／設定",
        ("comparative-evaluation", "isolated-poc", "ci"),
        "テレメトリ検証担当（候補）",
        "合成OPC UA、Modbus、MQTTの収集・転送・永続状態を分離して確かめる。",
        "専用の合成試験プロジェクト",
        "high",
        TELE,
        "mutating",
    )
    a.update(
        comparison_purpose="読み取り権限、送信再開、保持と検索の境界を比較する。",
        comparison_target="Redpanda／Nisshi、InfluxDB／GreptimeDB",
        standard_cdc_dependency="標準・CDCから独立。実設備・既存トピックは対象外。",
        synthetic_data_only=True,
        persistent_volumes=[
            "mqtt-state",
            "vector-sensor-state（定義にある場合）",
        ],
        published_ports=[],
        network_boundary="隔離Compose。設備接続の代替として配備しない。",
        adoption_decision="独立した評価。標準運用の採否は未決定。",
        evaluation_result="合成プロトコルごとの受入と10,001件連続送信・停止復帰の記録。",
        retention_reason="異常経路と独立した比較を再現するため。",
        removal_condition="関連する合成受入と比較履歴の移行先を確認後。",
        re_evaluation_condition="対象プロトコル、復帰条件、バッファや保持を変更するとき。",
        dependencies=[
            "product:mosquitto",
            "product:telegraf",
            "product:vector",
        ],
    )
    return a


def link_compose_components(index: dict[str, dict[str, Any]]) -> list[str]:
    """静的な製品参照と明示パスをサービスに結び付ける。"""
    linked: dict[str, set[str]] = defaultdict(set)
    for a in index.values():
        if a["record_type"] == "upstream-product":
            for item in a.get("version_evidence", []):
                linked[item["asset_id"]].add(a["asset_id"])
    gaps = []
    for a in index.values():
        if a["record_type"] != "compose-service":
            continue
        name, path = a["display_name"], a["path"]
        hints = COMPOSE_APP_REFS.get(
            f"{path}#{name}", COMPOSE_APP_REFS.get(name, [])
        )
        observed = linked[a["asset_id"]]
        targets = sorted(observed | {ref for ref in hints if ref in index})
        a["component_associations"] = [
            {
                "asset_id": ref,
                "basis": "structured-image-or-build"
                if ref in observed
                else "tracked-entrypoint-build-or-overlay-reference",
            }
            for ref in targets
        ]
        a["association_status"] = (
            "linked-static" if targets else "needs-review"
        )
        if not targets:
            gaps.append(a["asset_id"])
    return sorted(gaps)


def _path_from_edge(
    value: Any, index: dict[str, dict[str, Any]]
) -> str | None:
    if not isinstance(value, str):
        return None
    if value in index:
        return value
    if f"file:{value}" in index:
        return f"file:{value}"
    return None


def add_edges(
    evidence: dict[str, Any],
    files: list[dict[str, Any]],
    index: dict[str, dict[str, Any]],
) -> None:
    """候補の既知追跡パスだけを両方向に登録し、人手確認結果と混ぜない。"""
    edges = set()
    for row in evidence.get("candidate_calls", []):
        if isinstance(row, dict):
            edges.add(
                (
                    _path_from_edge(row.get("source"), index),
                    _path_from_edge(row.get("target"), index),
                    str(row.get("mechanism") or "static"),
                )
            )
    if "candidate_calls" not in evidence:
        for f in files:
            for edge in f.get("auto_calls", []):
                target = (
                    edge.get("target")
                    or edge.get("path")
                    or edge.get("asset_id")
                    if isinstance(edge, dict)
                    else edge
                )
                how = (
                    edge.get("mechanism") or edge.get("type")
                    if isinstance(edge, dict)
                    else "static"
                )
                edges.add(
                    (
                        f"file:{f['path']}",
                        _path_from_edge(target, index),
                        str(how or "static"),
                    )
                )
    for a, b, how in sorted(edges, key=repr):
        if not a or not b or a == b:
            continue
        how = (
            how if re.fullmatch(r"[A-Za-z0-9_:/ .-]{1,64}", how) else "static"
        )
        # Collectorの総合・ファイル別出力に同じ辺がある場合も1候補にまとめる。
        link_in = {"asset_id": a, "mechanism": how}
        link_out = {"asset_id": b, "mechanism": how}
        if link_in not in index[b]["auto_called_by"]:
            index[b]["auto_called_by"].append(link_in)
        if link_out not in index[a]["auto_calls"]:
            index[a]["auto_calls"].append(link_out)


def deployment_counts(assets: list[dict[str, Any]]) -> dict[str, Any]:
    """サービス名、静的イメージ参照、プロファイル、入口候補を数える。"""
    services = [a for a in assets if a["record_type"] == "compose-service"]
    profiles: Counter[str] = Counter()
    images: set[str] = set()
    variable_images = 0
    for service in services:
        observed = service["observed"]
        profiles.update(observed.get("profiles") or ["(宣言なし)"])
        image = observed.get("image")
        if isinstance(image, dict):
            if image.get("kind") == "external" and image.get("reference"):
                images.add(image["reference"])
            if image.get("kind") == "variable":
                variable_images += 1
    calls = [
        (x["mechanism"], x["asset_id"])
        for a in assets
        for x in a["auto_calls"]
    ]
    routes = {
        "shell": lambda key: key == "shell-command",
        "ci": lambda key: key in {"workflow-run", "workflow-uses"},
        "compose": lambda key: (
            key
            in {"compose-command", "compose-entrypoint", "compose-healthcheck"}
        ),
        "dockerfile": lambda key: key in {"docker-entrypoint", "docker-cmd"},
    }
    return {
        "unique_service_names": len({a["display_name"] for a in services}),
        "unique_external_image_references": len(images),
        "variable_image_service_definitions": variable_images,
        "service_definitions_by_profile": dict(sorted(profiles.items())),
        "entrypoint_candidates_by_route": {
            label: len(
                {asset for mechanism, asset in calls if predicate(mechanism)}
            )
            for label, predicate in routes.items()
        },
        "invocation_edges_by_mechanism": dict(
            sorted(Counter(mechanism for mechanism, _ in calls).items())
        ),
    }


def make_catalog(evidence: dict[str, Any]) -> dict[str, Any]:
    """証跡を調査範囲の正本にし、資産台帳を同じソース版に束ねる。"""
    repository = evidence.get("repository", {})
    commit = evidence.get("source_commit") or repository.get("head")
    dirty = evidence.get("dirty", repository.get("dirty"))
    files = (
        evidence.get("assets")
        if "assets" in evidence
        else evidence.get("files")
    )
    if (
        not isinstance(commit, str)
        or not GIT_SHA.fullmatch(commit)
        or dirty is not False
    ):
        raise ValueError("正式台帳にはクリーンなソースコミットが必要")
    if (
        not isinstance(files, list)
        or not files
        or not all(
            isinstance(f, dict) and safe_identifier(f.get("path"))
            for f in files
        )
    ):
        raise ValueError("証跡に無効なパスまたは資産がある")
    by_path = [f["path"] for f in files]
    if len(set(by_path)) != len(by_path):
        raise ValueError("証跡の追跡パスが重複")
    child_records, gaps = add_records(files)
    assets = [classify_file(f) for f in files] + child_records
    index = {a["asset_id"]: a for a in assets}
    assets.extend(
        product_record(item, child_records, index) for item in PRODUCTS
    )
    if "file:tests/compose/compose.telemetry.yaml" in index:
        assets.append(telemetry_record())
    index = {a["asset_id"]: a for a in assets}
    add_edges(evidence, files, index)
    association_gaps = link_compose_components(index)
    assets.sort(key=lambda a: a["asset_id"])
    provisional = [
        a["asset_id"]
        for a in assets
        if a["record_type"] in EXEC_KINDS
        and not a["auto_calls"]
        and not a["auto_called_by"]
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "source_commit": commit,
        "dirty": dirty,
        "review_status": "needs-review",
        "summary": {
            "evidence": evidence.get("summary")
            or evidence.get("counts")
            or {},
            "records": len(assets),
            "deployment_candidates": deployment_counts(assets),
            "by_kind": dict(
                sorted(Counter(a["asset_kind"] for a in assets).items())
            ),
            "by_record_type": dict(
                sorted(Counter(a["record_type"] for a in assets).items())
            ),
            "by_origin": dict(
                sorted(Counter(a["origin"] for a in assets).items())
            ),
            "by_scope": dict(
                sorted(
                    Counter(
                        s for a in assets for s in a["lifecycle_scope"]
                    ).items()
                )
            ),
            "high_change_risk": sum(
                a["change_risk"] == "high" for a in assets
            ),
            "high_privilege_candidates": sum(
                a.get("high_privilege_candidate", False) for a in assets
            ),
            "known_destructive_capable": sum(
                a["side_effects"] == "destructive-capable" for a in assets
            ),
            "human_review_pending": sum(
                a["review_status"] != "human-reviewed" for a in assets
            ),
            "evidence_redactions": evidence.get("redaction_summary", {}),
        },
        "coverage_gaps": gaps,
        "compose_association_gaps": association_gaps,
        "review_queues": {
            "no_static_edges_not_proof_of_isolation": provisional,
            "legacy_confirmed_paths": sorted(
                p for p in by_path if p in LEGACY or "writer_legacy" in p
            ),
            "duplicate_candidates": [],
            "duplicate_analysis_status": (
                "同名だけでは重複と判断しない。統合・削除は要確認。"
            ),
        },
        "assets": assets,
    }


def validate(catalog: dict[str, Any], evidence: dict[str, Any]) -> None:
    """対象版・登録範囲・参照・型の整合性を検証する。"""
    canonical = make_catalog(evidence)
    if (
        catalog.get("schema_version") != SCHEMA_VERSION
        or catalog.get("source_commit") != canonical["source_commit"]
        or catalog.get("dirty") is not False
    ):
        raise ValueError("JSON schemaまたはソースコミットが証跡と不一致")
    rows = catalog.get("assets")
    if not isinstance(rows, list) or not all(
        isinstance(a, dict) for a in rows
    ):
        raise ValueError("台帳資産の配列が不正")
    ids = [row.get("asset_id") for row in rows]
    if not all(isinstance(a, str) for a in ids) or len(ids) != len(set(ids)):
        raise ValueError("asset_idが不正または重複")
    available = set(ids)
    expected = {row["asset_id"] for row in canonical["assets"]}
    if available != expected:
        raise ValueError(
            "追跡ファイル・入口・Composeサービス・CIジョブの登録範囲が証跡と不一致"
        )
    if (
        catalog.get("compose_association_gaps")
        != canonical["compose_association_gaps"]
    ):
        raise ValueError("未解決のサービス関連が証跡と一致しない")
    canonical_rows = {row["asset_id"]: row for row in canonical["assets"]}
    for row in rows:
        if (
            not ASSET_REQUIRED.issubset(row)
            or row.get("asset_kind") not in KINDS
            or row.get("status") not in STATUSES
            or row.get("origin") not in ORIGINS
            or row.get("review_status") not in REVIEW
            or row.get("side_effects") not in EFFECTS | {None}
            or row.get("fail_closed") not in (True, False, "partial", None)
            or not safe_identifier(row.get("path"))
            or not isinstance(row.get("lifecycle_scope"), list)
            or not row["lifecycle_scope"]
            or not set(row["lifecycle_scope"]).issubset(SCOPES)
            or not all(
                isinstance(row.get(field), str) and row[field]
                for field in (
                    "display_name",
                    "license",
                    "primary_responsibility",
                    "runtime_location",
                    "status",
                    "owner_role",
                )
            )
        ):
            raise ValueError(
                f"必須資産スキーマの不一致: {row.get('asset_id')}"
            )
        if row["review_status"] == "human-reviewed":
            if not isinstance(
                row["last_reviewed_commit"], str
            ) or not GIT_SHA.fullmatch(row["last_reviewed_commit"]):
                raise ValueError("人手レビューの対象コミットがない")
        elif row["last_reviewed_commit"] is not None:
            raise ValueError("未確認資産に人手レビューのコミットを付けない")
        for rel in (
            "auto_calls",
            "auto_called_by",
            "reviewed_calls",
            "reviewed_called_by",
        ):
            if not isinstance(row[rel], list) or any(
                not isinstance(x, dict) or x.get("asset_id") not in available
                for x in row[rel]
            ):
                raise ValueError(f"呼び出し参照の不一致: {row['asset_id']}")
        if any(k not in available for k in row["dependencies"]):
            raise ValueError(f"依存参照の不一致: {row['asset_id']}")
        canonical_row = canonical_rows[row["asset_id"]]
        if row["record_type"] != canonical_row["record_type"]:
            raise ValueError("登録単位が証跡と一致しない")
        if row["record_type"] == "compose-service":
            fields = ("component_associations", "association_status")
            if any(row.get(field) != canonical_row[field] for field in fields):
                raise ValueError("サービスと関連資産のリンクが不一致")
        if row["record_type"] == "upstream-product":
            url = urlsplit(row.get("official_source", ""))
            if (
                not row.get("upstream_project")
                or url.scheme != "https"
                or not url.hostname
                or url.username
                or url.query
                or url.fragment
            ):
                raise ValueError(f"外部製品の公式参照不足: {row['asset_id']}")
        if "comparative-evaluation" in row["lifecycle_scope"] and row[
            "asset_id"
        ].startswith(("product:", "bundle:")):
            if not all(
                k in row
                for k in (
                    "comparison_purpose",
                    "comparison_target",
                    "standard_cdc_dependency",
                    "synthetic_data_only",
                    "persistent_volumes",
                    "published_ports",
                    "network_boundary",
                    "adoption_decision",
                    "evaluation_result",
                    "retention_reason",
                    "removal_condition",
                    "re_evaluation_condition",
                )
            ):
                raise ValueError(f"比較製品の調査欄不足: {row['asset_id']}")
        if row["side_effects"] == "destructive-capable" and not row.get(
            "runbook"
        ):
            raise ValueError("破壊的操作の照会先がない")
    if PRIVATE_TEXT.search(json.dumps(catalog, ensure_ascii=False)):
        raise ValueError("非公開情報の混入候補を検出した（値は表示しない）")


def _cell(value: Any) -> str:
    return (
        str(value)
        .replace("|", "｜")
        .replace("\n", " ")
        .replace("<", "＜")
        .replace(">", "＞")
    )


def render(catalog: dict[str, Any]) -> str:
    """機械可読正本から日本語の概要と全資産表を同期する。"""
    index = load_index()
    index.setdefault(CATALOG_PATH, DOC_METADATA)
    summary = catalog["summary"]
    scope = summary["by_scope"]
    no_edge = len(
        catalog["review_queues"]["no_static_edges_not_proof_of_isolation"]
    )
    redactions = summary["evidence_redactions"]
    lines = [
        f"# {DOC_METADATA['title']}",
        "",
        "> **静的収集に基づく初回人手レビュー用ドラフト**",
        "> 自動分類は確定判断ではありません。"
        f" `review_status=needs-review` を含み、"
        f"人手確認待ちは{summary['human_review_pending']}件です。",
        "> 実行時の呼出関係と配備境界はどちらも未確認です。",
        f"> 高権限候補{summary['high_privilege_candidates']}件と"
        f"破壊的操作候補{summary['known_destructive_capable']}件は"
        "人手レビュー対象です。",
        f"> 自動呼出候補なし{no_edge}件は孤立と判定していません。",
        "> 厳格な台帳CIは未有効。人手レビューと厳格CIは後続変更で実施します。",
        "",
        purpose_block(CATALOG_PATH, index),
        "",
        f"対象ソースコミット: `{catalog['source_commit']}`",
        "",
        "収集条件: クリーンな追跡済みソースのみ（dirty=false）。",
        "",
        "[機械可読正本](../reports/repository-software-catalog.json) / "
        "[静的収集証跡](../reports/repository-inventory-evidence.json) / "
        "[JSON Schema](../reports/repository-software-catalog.schema.json)",
        "",
        "この台帳は実行や配備を伴わない初回レビューのたたき台です。ロックや構成の存在は、採用・稼働・許認可の確認ではありません。"
        "ソースコミットは収集対象を識別し、表示用レンダラーと成果物の版はPRの最終コミットで識別します。",
        "",
        "## 使い方と判断の境界",
        "",
        "1. 標準、CDC、任意運用、比較・隔離PoC、CIを分けます。"
        " 外部製品のライセンスと、それを呼び出す自作コードの責務は別です。",
        "2. 呼出関係はJSON内で `auto_*` と `reviewed_*` を分けています。"
        " 自動検出なしは未呼出の証拠ではなく、停止・削除の根拠にしません。",
        "3. 高リスク、破壊的操作、機微ファイル、読取制限の順に確認します。"
        " 判明していない作用・権限・担当・ライセンスは未確認です。",
        "4. 例外・誤検出・未対応構造を人手で確定後にだけ厳格CIを検討します。"
        " 既存のリポジトリCIは使いますが、厳格な台帳CIは追加しません。",
        "",
        "収集では、システムに導入したPyYAML、または通常の仮想環境内の"
        "PyYAMLを使います。検証可能な範囲にパーサーがなければ"
        "未解析として扱い、構成を推測しません。",
        "",
        "再生成時は、収集スクリプトを含む対象コミットのクリーンな別checkoutで"
        "証跡を一時ファイルに書きます。成果物用のcheckoutで"
        " `tools/docs/repository_catalog.py` に `--evidence`、`--catalog`、"
        "`--markdown` を渡して生成します。`--check` を追加すると、"
        "書き換えずに対象版・範囲・参照・表示の一致を検査します。",
        "",
        "## 静的集計",
        "",
        "| 項目 | 件数 |",
        "| --- | ---: |",
    ]
    label = {
        "tracked_files": "追跡ファイル",
        "posix_executable_files": "POSIX実行bit",
        "python_files": "Pythonファイル",
        "shell_files": "Shellファイル",
        "sql_files": "SQLファイル",
        "browser_javascript_files": "ブラウザーJavaScript",
        "detected_python_entrypoints": "Python起点候補",
        "compose_files": "Composeファイル候補",
        "compose_services": "解析できたComposeサービス",
        "workflow_jobs": "解析できたワークフロージョブ",
    }
    for key, title in label.items():
        if key in summary["evidence"]:
            lines.append(f"| {title} | {summary['evidence'][key]} |")
    deployment = summary["deployment_candidates"]
    lines.append(
        f"| 異なるサービス名 | {deployment['unique_service_names']} |"
    )
    image_count = deployment["unique_external_image_references"]
    lines.append(f"| 異なる上流イメージ参照 | {image_count} |")
    variable_count = deployment["variable_image_service_definitions"]
    lines.append(f"| 変数指定のイメージを持つ定義 | {variable_count} |")
    for k, title in (
        ("records", "台帳レコード"),
        ("high_change_risk", "高変更リスク候補"),
        ("high_privilege_candidates", "強い権限の確認候補（明示分）"),
        ("known_destructive_capable", "破壊性を記載した資産（明示分）"),
        ("human_review_pending", "初回人手確認待ち"),
    ):
        lines.append(f"| {title} | {summary[k]} |")
    lines.extend(
        [
            "",
            "検出したサービスは解析できた定義単位の件数です。合成オーバーレイと標準サービスを合算した数は稼働コンテナ数ではありません。",
            "",
            f"追跡ファイル{summary['evidence']['tracked_files']}件は"
            "Gitで追跡された物理ファイルの件数です。"
            f"台帳{summary['records']}件は物理ファイルに加え、外部製品、"
            "Composeサービス、自作アプリケーション、比較評価"
            "コンポーネント、生成物などを扱う資産レコードの件数です。"
            "資産の種類によってはファイル自体の分類にも使うため、"
            "追跡ファイル数と用途別件数を足した値ではありません。",
            "件数の内訳は以下のとおりです。",
            "",
            "| IDの区分 | 件数 |",
            "| --- | ---: |",
            *(
                f"| `{_cell(prefix)}` | {count} |"
                for prefix, count in sorted(
                    Counter(
                        a["asset_id"].split(":", 1)[0]
                        for a in catalog["assets"]
                    ).items()
                )
            ),
            "",
            f"比較評価{scope.get('comparative-evaluation', 0)}件と"
            f"隔離PoC{scope.get('isolated-poc', 0)}件は区分に重複があり、"
            "単純合計できません。",
            "",
            "## 静的収集時の伏字・非掲載（redaction）",
            "",
            f"計{sum(redactions.values())}件は静的収集時に値・URL・パス"
            "等を伏せた、または証跡に採らなかった回数です。"
            "除外したファイルや台帳対象外資産の件数ではありません。"
            "同じ対象で複数の理由を数えることがあります。"
            "省いた元の値は掲載しません。",
            "",
            "| 理由コード | 件数 |",
            "| --- | ---: |",
            *(
                f"| `{_cell(reason)}` | {count} |"
                for reason, count in sorted(redactions.items())
            ),
            "",
            "## 後続レビュー計画",
            "",
            "1. 高権限・破壊的操作の候補を先に確認し、作用と権限を記録する。",
            "2. 台帳の未確認レコードを確認し、実行時の呼出と配備境界の"
            "証跡を後続変更で記録する。候補なしは孤立ではなく未判定とする。",
            "3. 誤検出・例外・未対応の構造を人手で整理してから、"
            "厳格な台帳CIを別の変更で有効化する。",
            "",
            "## 用途から探す",
            "",
            "| 区分（重複あり） | 件数 |",
            "| --- | ---: |",
        ]
    )
    lines.extend(f"| {k} | {n} |" for k, n in summary["by_scope"].items())
    lines.extend(["", "### プロファイルと起点候補", ""])
    profiles = deployment["service_definitions_by_profile"]
    lines.extend(
        f"- プロファイル {_cell(p)}: 定義{n}件" for p, n in profiles.items()
    )
    entry = deployment["entrypoint_candidates_by_route"]
    lines.extend(
        f"- {_cell(route)}: 追跡済み起点候補{n}件"
        for route, n in entry.items()
    )
    lines.extend(
        [
            "",
            "複数の宣言を持つ定義はプロファイル別に重複します。"
            "変数の実値、未解決の起点、実際の起動状況は数えていません。",
        ]
    )

    lines.extend(
        [
            "",
            "## 外部製品と比較の根拠",
            "",
            "| 製品 | 責務 | 配布条件・確認先 | 評価結果・次の判断 |",
            "| --- | --- | --- | --- |",
        ]
    )
    for a in catalog["assets"]:
        if not a["asset_id"].startswith(("product:", "bundle:")):
            continue
        name = _cell(a["display_name"])
        if "official_source" in a:
            name = f"[{name}]({a['official_source']})"
        source = a["tests_evidence"][0]
        provenance = f"[参照](../../{source})"
        evaluation = a.get("evaluation_result", "比較資産としては未分類。")
        if "re_evaluation_condition" in a:
            evaluation += " 再評価: " + a["re_evaluation_condition"]
        lines.append(
            f"| {name} | {_cell(a['primary_responsibility'])} | "
            f"{_cell(a['license'])}・{provenance} | {_cell(evaluation)} |"
        )
    lines.extend(
        [
            "",
            "## 優先レビュー",
            "",
            "以下は確定した削除・変更一覧ではありません。",
            "",
        ]
    )
    for a in catalog["assets"]:
        if a["side_effects"] == "destructive-capable":
            lines.append(
                f"- `{a['path']}`: {a['primary_responsibility']} "
                f"[運用資料](../../{a['runbook']})"
            )
    for gap in catalog["compose_association_gaps"]:
        lines.append(f"- 関連先が要確認: {gap}")
    for gap in catalog["coverage_gaps"]:
        lines.append(f"- {_cell(gap)}")
    queues = catalog["review_queues"]
    legacy = len(queues["legacy_confirmed_paths"])
    lines.extend(
        [
            "",
            f"- 呼出候補なし: {no_edge}件。孤立とは断定しません。",
            f"- 明示の旧互換パス: {legacy}件。未使用だけでは追加しません。",
            "- 影響・秘密境界・維持の採否が未確認の項目はJSONで追跡します。",
            "",
            "## 全追跡資産",
            "",
            "テーブルはファイルの分類候補です。サービス・CIジョブ・外部製品、入口、候補依存、版と境界の詳細は機械可読正本にあります。",
            "",
        ]
    )
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in catalog["assets"]:
        if a["asset_id"].startswith("file:"):
            groups[
                a["path"].split("/")[0] if "/" in a["path"] else "ルート"
            ].append(a)
    for group, rows in sorted(groups.items()):
        lines.extend(
            [
                f"### {_cell(group)}（{len(rows)}件）",
                "",
                "| パス | 分類候補 | 責務候補 | リスク |",
                "| --- | --- | --- | --- |",
            ]
        )
        for a in rows:
            lines.append(
                f"| `{a['path']}` | {a['asset_kind']} | "
                f"{_cell(a['primary_responsibility'])} | {a['change_risk']} |"
            )
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    """生成または読み取り専用照合を実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--markdown", type=Path, required=True)
    parser.add_argument(
        "--check",
        action="store_true",
        help="既存ファイルを検証し、書き換えない",
    )
    args = parser.parse_args()
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    if args.check:
        catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
        validate(catalog, evidence)
        if args.markdown.read_text(encoding="utf-8") != render(catalog):
            raise ValueError(
                "Markdown版が同じソースコミットとJSON内容と同期していない"
            )
    else:
        catalog = make_catalog(evidence)
        validate(catalog, evidence)
        args.catalog.write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        args.markdown.write_text(render(catalog), encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        raise SystemExit(f"CATALOG_VALIDATION_FAILED: {exc}") from None
