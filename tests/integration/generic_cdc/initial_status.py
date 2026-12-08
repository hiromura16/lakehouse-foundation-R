"""初回受入の探針。本文・資格情報・例外はそのまま出さない。"""

import argparse
import json
import sys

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


def exact_offset(text: str, topic: str, count: int) -> bool:
    """明示した合成topicのpartition 0に初回件数が揃ったか検査。"""
    return count in (1, 2) and text == f"{topic}:0:{count}\n"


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
        "stage", choices=("put", "connect", "offset", "native")
    )
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--topic")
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
