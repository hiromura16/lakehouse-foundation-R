"""初回受入の探針。本文・資格情報・例外はそのまま出さない。"""

import argparse
import hashlib
import json
import re
import sys

CONNECT_IMAGE = "quay.io/debezium/connect:3.6.4.Final"
_SQLSERVER = "io.debezium.connector.sqlserver.SqlServerConnector"
_DIGEST = r"sha256:[0-9a-f]{64}"
_VERSION = (
    r"[0-9]{1,4}(?:[.][0-9]{1,4}){1,4}"
    r"(?:[.]Final|[+-][0-9]{1,6}(?:-LTS)?|-LTS)?"
)
_RUNTIME_STAGES = ("connect-worker", "connect-java", "connect-image")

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


def connect_plugin(data: object) -> dict | None:
    """版番号を条件にせず、対象ソースプラグインの登録だけ照合する。"""
    if not isinstance(data, list):
        return None
    matches = [
        row
        for row in data
        if isinstance(row, dict) and row.get("class") == _SQLSERVER
    ]
    if len(matches) == 1 and matches[0].get("type") == "source":
        return matches[0]
    return None


def version_evidence(value: object) -> str:
    """公開できる版番号の構文だけを通し、偽の証跡を出さない。"""
    if isinstance(value, str) and re.fullmatch(_VERSION, value):
        return value
    return "UNAVAILABLE"


def runtime_evidence(stage: str, raw: str) -> dict[str, str]:
    """取得不能な値も診断だけに留め、合否を変えない。"""
    if stage == "connect-java":
        build = re.search(r"[(]build ([^() ]+)[)]", raw)
        return {"JAVA": version_evidence(build[1] if build else None)}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if stage == "connect-worker":
        version = data.get("version") if isinstance(data, dict) else None
        return {"WORKER": version_evidence(version)}
    image_id, repo_digest = "UNAVAILABLE", "UNAVAILABLE"
    if isinstance(data, dict):
        ident = data.get("image_id")
        if isinstance(ident, str) and re.fullmatch(_DIGEST, ident):
            image_id = ident
        refs = data.get("repo_digests")
        if isinstance(refs, list):
            known = {
                ref
                for ref in refs
                if isinstance(ref, str)
                and re.fullmatch(r"quay[.]io/debezium/connect@" + _DIGEST, ref)
            }
            if len(known) == 1:
                repo_digest = next(iter(known))
    return {"ENGINE_IMAGE_ID": image_id, "REPO_DIGEST": repo_digest}


def offset_fingerprint(data: object) -> str | None:
    """正のSQLコミット位置だけを確認し、元の値は公開しない。"""
    if not isinstance(data, dict) or not isinstance(data.get("offsets"), list):
        return None
    offsets = data["offsets"]
    if len(offsets) != 1 or not isinstance(offsets[0], dict):
        return None
    row = offsets[0]
    offset = row.get("offset")
    lsn = offset.get("commit_lsn") if isinstance(offset, dict) else None
    if (
        not isinstance(row.get("partition"), dict)
        or not isinstance(lsn, str)
        or re.fullmatch(r"[0-9a-fA-F:]+", lsn) is None
        or not lsn.replace(":", "").lstrip("0")
    ):
        return None
    canonical = json.dumps(
        [row["partition"], lsn.lower()], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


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
        choices=(
            "put",
            "connect",
            "offset",
            "native",
            "empty-group",
            "connect-plugin",
            "connect-offset",
        )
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
    if args.stage in _RUNTIME_STAGES:
        for label, observed in runtime_evidence(
            args.stage, raw if len(raw) <= 65536 else ""
        ).items():
            print(f"GENERIC_CDC_CONNECT_{label}={observed}")
        return 0
    if len(raw) > 65536:
        return 1
    if args.stage in ("connect-plugin", "connect-offset"):
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return 1
        if args.stage == "connect-plugin":
            plugin = connect_plugin(data)
            if plugin is None:
                return 1
            version = version_evidence(plugin.get("version"))
            print(f"GENERIC_CDC_CONNECT_SQLSERVER_PLUGIN={version}")
        else:
            fingerprint = offset_fingerprint(data)
            if fingerprint is None:
                return 1
            print(fingerprint)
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
