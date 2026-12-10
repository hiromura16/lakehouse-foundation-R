"""初回受入の探針。本文・資格情報・例外はそのまま出さない。"""

import argparse
import json
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_LOCK = _ROOT / "infra/cdc-infrastructure/images.lock.json"
_CONNECT_VERSIONS = {"3.7.1.Final": "4.3.1", "3.6.4.Final": "4.3.0"}
_SQLSERVER = "io.debezium.connector.sqlserver.SqlServerConnector"
_RUNTIME_STAGES = ("connect-worker", "connect-plugin", "connect-java")

_STATES = {
    "UNASSIGNED",
    "RUNNING",
    "PAUSED",
    "FAILED",
    "DESTROYED",
    "RESTARTING",
    "STOPPED",
}


def _state(value):
    if isinstance(value, str) and value in _STATES:
        return value
    return "UNKNOWN"


def classify(text: str) -> str:
    """既知の原因分類だけを返す。サービス応答本文は表示しない。"""
    rules = (
        ("SQL_LOGIN", ("login failed", "sqlserverexception: login")),
        ("TLS", ("pkix", "certificate", "sslhandshakeexception")),
        ("SQL_PERMISSION", ("permission was denied", "not authorized")),
        ("CONFIG_PROVIDER", ("fileconfigprovider", "config provider")),
        ("TRANSFORM_CONFIG", ("insertheader", "topicnamematches")),
        ("SQL_CDC_METADATA", ("capture instance", "capture_instance")),
        ("KAFKA_TOPIC", ("unknowntopicorpartition", "topic authorization")),
        ("TIMEOUT", ("timeout", "timed out")),
    )
    lowered = text.casefold()
    return next(
        (
            name
            for name, needles in rules
            if any(needle in lowered for needle in needles)
        ),
        "UNKNOWN",
    )


def connect_status(doc: object) -> tuple[bool, str]:
    """コネクターと単一taskがともにRUNNINGか検査する。"""
    if not isinstance(doc, dict):
        return False, "INVALID"
    connector = doc.get("connector")
    tasks = doc.get("tasks")
    if not isinstance(connector, dict) or not isinstance(tasks, list):
        return False, "INVALID"
    state = _state(connector.get("state"))
    if len(tasks) != 1 or not isinstance(tasks[0], dict):
        return False, f"connector={state} tasks=unexpected"
    task = _state(tasks[0].get("state"))
    traces = " ".join(
        item["trace"]
        for item in (connector, tasks[0])
        if isinstance(item.get("trace"), str)
    )
    reason = classify(traces)
    return state == task == "RUNNING", (
        f"connector={state} task={task} reason={reason}"
    )


def connect_runtime(
    stage: str, raw: str, release: str, java_tag: str
) -> tuple[str, str] | None:
    """実コンテナーの応答から、固定した期待値だけを照合・公開する。"""
    worker = _CONNECT_VERSIONS.get(release)
    if worker is None:
        return None
    if stage == "connect-java":
        pinned = re.fullmatch(
            r"(21[.][0-9.]+)_([0-9]+)-jre-ubi9-minimal", java_tag
        )
        if not pinned:
            return None
        version, build = pinned.groups()
        runtime = f"{version}+{build}"
        lines = raw.splitlines()
        if (
            len(lines) == 3
            and re.fullmatch(
                rf'openjdk version "{re.escape(version)}"(?: .*)?',
                lines[0],
            )
            and re.search(
                rf"[(]build {re.escape(runtime)}(?:-LTS)?[)]", lines[1]
            )
        ):
            return "JAVA", runtime
        return None
    data = json.loads(raw)
    if stage == "connect-worker":
        if isinstance(data, dict) and data.get("version") == worker:
            return "WORKER", worker
        return None
    if stage == "connect-plugin" and isinstance(data, list):
        matches = [
            row
            for row in data
            if isinstance(row, dict) and row.get("class") == _SQLSERVER
        ]
        if (
            len(matches) == 1
            and matches[0].get("type") == "source"
            and matches[0].get("version") == release
        ):
            return "SQLSERVER_PLUGIN", release
    return None


def exact_offset(text: str, topic: str, count: int) -> bool:
    """明示した合成topicのpartition 0に初回件数が揃ったか検査。"""
    return count in (1, 2) and text == f"{topic}:0:{count}\n"


def empty_group_status(text: str, group: str) -> bool:
    """Kafka 4.3.2 の非詳細 --describe --state を厳密に判定する。"""
    if (
        re.fullmatch(
            r"foundation-r-cdc-e2e-[0-9]+-[0-9]+-generic-consumer", group
        )
        is None
    ):
        return False
    lines = [line.split() for line in text.splitlines() if line.strip()]
    header = "GROUP COORDINATOR (ID) ASSIGNMENT-STRATEGY STATE #MEMBERS"
    if len(lines) != 2 or lines[0] != header.split():
        return False
    row = lines[1]
    return (
        len(row) == 6
        and row[0] == group
        and row[1] == "generic-broker:9092"
        and re.fullmatch(r"\([0-9]+\)", row[2]) is not None
        and re.fullmatch(r"[-a-zA-Z0-9_]+", row[3]) is not None
        and row[4:] == ["Empty", "0"]
    )


def native_summary(text: str) -> list[str]:
    """実装と同じ固定コード・位相だけを通し、行そのものは出さない。"""
    from native.cdc import BATCH_PHASES, PUBLIC_CODES

    result = []
    for line in text.splitlines():
        if not line.startswith("{") or len(line) > 1024:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        event = row.get("event")
        code = row.get("code")
        if not isinstance(code, str) or code not in PUBLIC_CODES:
            continue
        if event == "cdc.runtime_stopped" and set(row) == {"event", "code"}:
            result.append(f"runtime-stopped code={code}")
        elif event == "cdc.batch_stopped" and set(row) == {
            "event",
            "code",
            "stage",
        }:
            stage = row["stage"]
            if isinstance(stage, str) and stage in BATCH_PHASES:
                result.append(f"batch-stopped code={code} stage={stage}")
    return list(dict.fromkeys(result))[-8:] or ["NO_APPROVED_STOP_EVENT"]


def main() -> int:
    """探針は閉じた語彙だけを出力し、不合格時は非ゼロを返す。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=("put", "connect", "offset", "native", "empty-group")
        + _RUNTIME_STAGES,
    )
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--topic")
    parser.add_argument("--group", default="")
    parser.add_argument("--count", type=int)
    args = parser.parse_args()
    if args.stage == "native":
        text = sys.stdin.read(262145)
        for event in (
            native_summary(text)
            if len(text) <= 262144
            else ("LOG_INPUT_TOO_LARGE",)
        ):
            print(f"GENERIC_CDC_NATIVE_STATUS {event}")
        return 0
    raw = sys.stdin.read(65537)
    if len(raw) > 65536:
        return 1
    if args.stage in _RUNTIME_STAGES:
        try:
            expected = json.loads(_LOCK.read_text(encoding="utf-8"))
            evidence = connect_runtime(
                args.stage,
                raw,
                expected["connect"]["tag"],
                expected["jre_ubi"]["tag"],
            )
        except (ValueError, KeyError, TypeError, OSError, RecursionError):
            evidence = None
        if evidence is None:
            return 1
        label, observed = evidence
        print(f"GENERIC_CDC_CONNECT_{label}={observed}")
        return 0
    if args.stage == "empty-group":
        return 0 if empty_group_status(raw, args.group) else 1
    if args.stage == "put":
        print(f"GENERIC_CDC_CONNECT_PUT_REASON={classify(raw)}")
        return 0
    if args.stage == "offset":
        return 0 if exact_offset(raw, args.topic, args.count) else 1
    try:
        ready, summary = connect_status(json.loads(raw))
    except (ValueError, RecursionError):
        ready, summary = False, "INVALID"
    if not args.quiet:
        print(f"GENERIC_CDC_CONNECT_STATUS {summary}")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
