"""CDC基盤隔離テストで使う副作用のない証拠検査。"""

import json
import re
from time import monotonic, sleep

DATABASE = "FixtureStageThree"
SCHEMA = "cdc_transport"
FIRST = "synthetic_readings"
SECOND = "synthetic_samples"
PK = "fixture_id"
LABEL = "fixture_label"
TABLES = (FIRST, SECOND)
CDC_CATALOGS = ("change_tables", "captured_columns", "lsn_time_mapping")
# MCRの2022-CU27-GDR2-ubuntu-22.04（16.0.4315.2）のlinux/amd64。
SQL_FIXTURE_IMAGE = (
    "mcr.microsoft.com/mssql/server@sha256:"
    "11927f5edc5122658e90b3a80ee36e8aef779310bf771415c1d89271859c73fd"
)
SQL_CATALOG_FIXTURE_READER = "fixture_cdc_reader"
FIXTURE_IDS = (
    "CdcInfrastructureSnapshot",
    "CdcInfrastructureStream",
    "CdcInfrastructureAfterRestart",
    "CdcInfrastructureCold",
)

# Connect 4.3.1の既定flush間隔・上限に短いREST観測余裕を足す。
CONNECT_OFFSET_FLUSH_SECONDS = 60
CONNECT_OFFSET_FLUSH_TIMEOUT_SECONDS = 5
DURABLE_LSN_SECONDS = (
    CONNECT_OFFSET_FLUSH_SECONDS + CONNECT_OFFSET_FLUSH_TIMEOUT_SECONDS + 10
)


class FixtureError(ValueError):
    """Docker/HTTP/SQLの非公開エラー本文を出力対象から外す。"""


def check(condition, code="EVIDENCE_MISSING"):
    """想定外の成功・欠落は固定診断で停止する。"""
    if not condition:
        raise FixtureError(code)


def private_log_match(logs, reader_value, trust_value):
    """完全一致の範囲を変えず、固定の分類だけを返す。"""
    reader_found = reader_value.encode("ascii") in logs
    trust_found = bool(trust_value) and trust_value.encode("ascii") in logs
    if reader_found and trust_found:
        return "BOTH"
    if reader_found:
        return "SQL_READER"
    if trust_found:
        return "TLS_STORE"
    return None


# Debeziumの [%c] とConnectの (%c:%L) だけを解釈する。
_LOG_RECORD = re.compile(
    rb"^(?:[^|\r\n]{1,100}\|\s*)?\[?\d{4}-\d{2}-\d{2}[ T]"
)
_LOG_SOURCE = re.compile(
    rb" (?:\[([A-Za-z0-9_.$]+)\]|\(([A-Za-z0-9_.$]+):\d+\))\s*$",
    re.MULTILINE,
)
_LOG_SOURCE_PREFIXES = (
    (b"io.debezium.jdbc.JdbcConnection", "DBZ_JDBC"),
    (b"io.debezium.connector.sqlserver.", "DBZ_SQLSERVER"),
    (b"io.debezium.", "DBZ_OTHER"),
    (b"com.microsoft.sqlserver.jdbc.", "MSSQL_JDBC"),
    (b"org.apache.kafka.connect.", "KAFKA_CONNECT"),
    (b"org.apache.kafka.", "KAFKA_OTHER"),
)


def private_log_origins(logs, trust_value):
    """合成TLS値のあるレコードを固定の発生元ラベルだけに写す。"""
    if not trust_value:
        return ()
    marker = trust_value.encode("ascii")
    labels = set()
    # 複数行設定ダンプでは、ロガー名が値を含む行の後ろに現れる。
    record = []

    def classify(lines):
        payload = b"\n".join(lines)
        if marker not in payload:
            return
        sources = list(_LOG_SOURCE.finditer(payload))
        if not sources:
            labels.add("UNKNOWN")
            return
        source = sources[-1].group(1) or sources[-1].group(2)
        for prefix, label in _LOG_SOURCE_PREFIXES:
            if source.lower().startswith(prefix.lower()):
                labels.add(label)
                return
        labels.add("UNKNOWN")

    for line in logs.splitlines():
        if _LOG_RECORD.match(line) and record:
            classify(record)
            record.clear()
        record.append(line)
    classify(record)
    return tuple(sorted(labels or ({"UNKNOWN"} if marker in logs else set())))


def poll(observe, accept, *, seconds):
    """観測値が条件を満たすまでのみ、上限付きで待つ。"""
    end = monotonic() + seconds
    while True:
        result = observe()
        if accept(result):
            return result
        if monotonic() >= end:
            raise FixtureError("OBSERVATION_TIMEOUT")
        sleep(1)


def patched_runtime(version):
    """Java 21系列の数値パッチ・ビルドだけを比較し、EAや他系列は止める。"""
    parts = re.fullmatch(r"21\.0\.(\d+)(?:\.(\d+))?\+(\d+)(?:-LTS)?", version)
    return bool(
        parts
        and tuple(int(item or 0) for item in parts.groups()) >= (13, 1, 2)
    )


def typed_payload(document, *, tombstone=False):
    """DebeziumのJSON Schema付き文書だけを証拠として扱う。"""
    if tombstone and document is None:
        return None
    check(
        isinstance(document, dict)
        and set(document) == {"schema", "payload"}
        and isinstance(document["schema"], dict)
        and document["schema"].get("type") == "struct"
        and isinstance(document["payload"], dict),
        "CDC_FORMAT_TYPED_ENVELOPE",
    )
    return document["payload"]


def decode_events(payload, count):
    """Schema付きJSONとtombstone以外を成功扱いしない。"""
    rows = payload.splitlines()
    check(len(rows) == count, "CDC_FORMAT_ROW_COUNT")
    events = []
    for record in rows:
        key, separator, body = record.partition(b"\t")
        check(
            separator == b"\t" and bool(key) and bool(body),
            "CDC_FORMAT_KEY_VALUE_SEPARATOR",
        )
        identity = typed_payload(cdc_json(key))
        check(
            type(identity) is dict and set(identity) == {PK},
            "CDC_FORMAT_KEY_SHAPE",
        )
        identifier = identity[PK]
        check(identifier in FIXTURE_IDS, "CDC_FORMAT_KEY_UNEXPECTED")
        value = typed_payload(cdc_json(body), tombstone=True)
        if value is None:
            events.append((identifier, "t", None, None, None))
            continue
        check(type(value) is dict, "CDC_FORMAT_ENVELOPE")
        source = value.get("source")
        check(
            type(source) is dict
            and source.get("db") == DATABASE
            and source.get("schema") == SCHEMA
            and source.get("table") == FIRST,
            "CDC_FORMAT_SOURCE_SCOPE",
        )
        op = value.get("op")
        check(op in ("r", "c", "u", "d"), "CDC_FORMAT_OPERATION")
        check("commit_lsn" in source, "CDC_FORMAT_COMMIT_LSN")
        commit = source["commit_lsn"]
        check(
            (op == "r" and commit is None)
            or (
                isinstance(commit, str)
                and bool(re.fullmatch(r"[0-9a-fA-F:]+", commit))
            ),
            "CDC_FORMAT_COMMIT_LSN",
        )
        check({"before", "after"} <= value.keys(), "CDC_FORMAT_ROW_IMAGES")
        before, after = value["before"], value["after"]
        check((before is None) == (op in ("r", "c")), "CDC_FORMAT_ROW_IMAGES")
        check((after is None) == (op == "d"), "CDC_FORMAT_ROW_IMAGES")
        for image in (before, after):
            if image is not None:
                check(
                    type(image) is dict and image.get(PK) == identifier,
                    "CDC_FORMAT_ROW_KEY_MISMATCH",
                )
                check(LABEL in image, "CDC_FORMAT_ROW_IMAGES")
        events.append(
            (
                identifier,
                op,
                None if before is None else before[LABEL],
                None if after is None else after[LABEL],
                commit,
            )
        )
    return events


def cdc_json(raw):
    """破損JSONの本文を出さず、診断上だけ分ける。"""
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError) as error:
        raise FixtureError("CDC_FORMAT_JSON") from error


def persisted(runtime, previous, *, commit=None):
    """LSNの初期化または進行を証明するまで、再起動しない。"""
    receipt = "ABSENT"

    def exact(current):
        """実際に観測した状態だけを、非公開のLSNを使わず分類する。"""
        nonlocal receipt
        if not current:
            receipt = "ABSENT"
        elif current == previous:
            receipt = "UNCHANGED"
        elif (
            commit is not None and current[0]["offset"]["commit_lsn"] != commit
        ):
            receipt = "DIFFERENT_LSN"
        else:
            return True
        return False

    try:
        return poll(runtime.offsets, exact, seconds=DURABLE_LSN_SECONDS)
    except FixtureError as error:
        if str(error) == "OBSERVATION_TIMEOUT":
            print(f"CDC_INFRA_DURABLE_OFFSET={receipt}", flush=True)
            raise FixtureError("CDC_DURABLE_LSN_TIMEOUT") from None
        raise


def assert_events(runtime, expected):
    """件数・順序・内容を照合し、余計な再snapshotを拒否する。"""
    try:
        count = poll(
            runtime.high_primary,
            lambda value: value >= len(expected),
            seconds=90,
        )
    except FixtureError as error:
        if str(error) == "OBSERVATION_TIMEOUT":
            raise FixtureError("CDC_PRIMARY_HIGH_WATERMARK_TIMEOUT") from None
        raise
    got = runtime.events(count)
    check(len(got) == len(expected), "CDC_EVENT_COUNT_MISMATCH")
    check(
        [event[1] for event in got] == [event[1] for event in expected],
        "CDC_EVENT_OPERATION_ORDER_MISMATCH",
    )
    check([event[:4] for event in got] == expected, "CDC_EVENT_VALUE_MISMATCH")
    return next(
        (event[4] for event in reversed(got) if event[4] is not None), None
    )


def process_argv_rows(payload):
    """Engineが絞ったPIDと無省略のコマンド列だけ受け付ける。"""
    rows = payload.splitlines()
    return (
        len(rows) >= 2
        and rows[0].split() == [b"PID", b"COMMAND"]
        and all(
            re.fullmatch(rb"\s*[1-9][0-9]*[ \t]+\S.*", row) for row in rows[1:]
        )
    )


def prepare_and_start_worker(compose, preflight, attach, service):
    """broker証跡とSQLネットワークを先に確かめてからworkerを開始する。"""
    preflight()
    compose("up", "--no-start", "--no-deps", "--pull", "never", service)
    attach()
    compose("start", service)


def approved_capture_fixture(host, database):
    """作成済みの合成DBとループバックにジョブ操作を閉じ込める。"""
    return host == "localhost" and database == DATABASE


def worker_receipt(content):
    """RESTの状態と障害の大分類だけを公開し、エラー本文を返さない。"""
    allowed = {
        "RUNNING",
        "FAILED",
        "UNASSIGNED",
        "RESTARTING",
        "PAUSED",
        "STOPPED",
    }
    if not isinstance(content, dict):
        return "UNKNOWN", "UNKNOWN", "UNKNOWN"
    connector = content.get("connector")
    tasks = content.get("tasks")
    task = tasks[0] if isinstance(tasks, list) and len(tasks) == 1 else None
    connector_state = (
        connector.get("state") if isinstance(connector, dict) else None
    )
    task_state = task.get("state") if isinstance(task, dict) else None
    trace = task.get("trace") if isinstance(task, dict) else None
    if not isinstance(trace, str):
        trace = ""
    text = trace.casefold()
    if (
        "select permission was denied" in text
        or "execute permission was denied" in text
    ):
        cause = "SQL_PERMISSION"
    elif "certificate" in text and ("tls" in text or "ssl" in text):
        cause = "SQL_OR_BROKER_TLS"
    elif "authorizationexception" in text:
        cause = "KAFKA_AUTHORIZATION"
    elif "unknowntopicorpartitionexception" in text:
        cause = "KAFKA_TOPIC_UNAVAILABLE"
    elif "sqlserverexception" in text:
        cause = "SQL_DRIVER"
    elif text:
        cause = "OTHER"
    else:
        cause = "NOT_REPORTED"
    return (
        connector_state
        if isinstance(connector_state, str) and connector_state in allowed
        else "UNKNOWN",
        task_state
        if isinstance(task_state, str) and task_state in allowed
        else "UNKNOWN",
        cause,
    )


def high_receipt(value):
    """topic名と具体offsetを出さず、観測値があるかを固定文字にする。"""
    if type(value) is int and value >= 0:
        return "PRESENT" if value else "EMPTY"
    return "UNKNOWN"


def console_receipt(stderr):
    """raw stderrを公開せず、直接partition読み取りの失敗を分類する。"""
    text = stderr.lower()
    if b"timeoutexception" in text or b"timed out" in text:
        return "CDC_READ_TIMEOUT_AFTER_HIGH"
    if (
        b"unrecognized option" in text
        or b"unrecognizedoptionexception" in text
    ):
        return "CDC_READ_CLI_OPTION_REJECTED"
    if b"authorizationexception" in text:
        return "CDC_READ_AUTHORIZATION_FAILED"
    return "CDC_READ_COMMAND_FAILED"


def allows_catalog_fixture(container_evidence, binding, site, port):
    """所有ラベル・固定像・loopbackのlistenerが同じ隔離実体か照合。"""
    return (
        re.fullmatch(r"foundation-r-sqlserver-[0-9a-f]{16}", site) is not None
        and port.isdecimal()
        and 0 < int(port) <= 65535
        and container_evidence == [True, SQL_FIXTURE_IMAGE, site]
        and container_evidence[0] is True
        and binding == "127.0.0.1:" + port
    )


def catalog_fixture_grants():
    """当合成readerに必要な2つの正準object-level SELECTだけを返す。"""
    return tuple(
        f"GRANT SELECT ON OBJECT::[cdc].[{table}] "
        f"TO [{SQL_CATALOG_FIXTURE_READER}]"
        for table in CDC_CATALOGS[:2]
    )


def fixture_acl_baseline(rows):
    """直前の許容状態は、接続権のみまたは暗黙接続で直接付与なし。"""
    connect = (None, None, 0, 0, 0, "G", "CONNECT")
    if rows == []:
        return "EMPTY"
    if rows == [connect]:
        return "DATABASE_CONNECT"
    return None


def exact_fixture_catalog_acl(object_ids):
    """このDBで照合した2つの異なるobject IDを固定ACLへ写す。"""
    if (
        type(object_ids) is not tuple
        or len(object_ids) != 2
        or any(type(item) is not int or item <= 0 for item in object_ids)
        or len(set(object_ids)) != 2
    ):
        return None
    return {
        ("cdc", name, 1, oid, 0, "G", "SELECT")
        for name, oid in zip(CDC_CATALOGS[:2], object_ids, strict=True)
    }


def fixture_catalog_acl_matches(before, after, granted):
    """許可済みの2 objectだけ追加され、以前の権限が不変か照合。"""
    return (
        fixture_acl_baseline(before) is not None
        and granted is not None
        and len(after) == len(before) + 2
        and set(after) == set(before) | granted
    )
