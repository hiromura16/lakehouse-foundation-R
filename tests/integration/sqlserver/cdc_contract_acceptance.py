"""合成SQL Serverだけで任意選定表の接続・捕捉契約を検査する。"""

import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from time import monotonic, sleep

import pymssql
from acceptance import SOURCE
from cdc_infrastructure_evidence import (
    DATABASE,
    FIRST,
    LABEL,
    PK,
    SCHEMA,
    TABLES,
    approved_capture_fixture,
)

READER = "fixture_cdc_reader"
WRITER = "fixture_cdc_writer"
READER_ROLE = "fixture_transport_read"
WRITER_ROLE = "fixture_transport_write"
SIBLING = "fixture_sibling_v1"
SIBLING_ROLE = "fixture_sibling_reader"
EMPTY_LSN = bytes(10)
EXPECTED_MAJOR = 16


def numeric_code(value):
    """SQLエラーで出力可能なのは固定範囲内の整数だけ。"""
    return type(value) is int and 0 <= value <= 999999


class CaptureNotReady(AssertionError):
    """DB名・ジョブ名・LSNを出さず、診断を定型化する。"""

    def __init__(self, probe, scanner_present, scanner_error=None):
        super().__init__()
        self.probe = probe
        self.scanner_present = scanner_present
        self.scanner_error = scanner_error


class AgentNotReady(AssertionError):
    """Agentの新規セッション未確認と、限定したTLSシグナルを区別する。"""

    def __init__(self, tls_observation):
        super().__init__()
        self.tls_observation = tls_observation


@contextmanager
def connect(settings, *, transactional=False):
    """読み取り側の既存一時CA設定で、合成ループバックだけに接続する。"""
    with SOURCE.tls_configuration(settings):
        session = pymssql.connect(
            server="lh_source_target",
            port=settings["SOURCE_SQLSERVER_PORT"],
            database=settings["SOURCE_SQLSERVER_DATABASE"],
            user=settings["SOURCE_SQLSERVER_USER"],
            password=settings["SOURCE_SQLSERVER_PASSWORD"],
            login_timeout=4,
            timeout=12,
            encryption="require",
            autocommit=not transactional,
            charset="UTF-8",
        )
        try:
            yield session
        finally:
            session.close()


def execute(settings, statement, arguments=()):
    """接続を使い回さず、実際の確定済み結果だけを受け取る。"""
    with connect(settings) as session:
        cursor = session.cursor()
        cursor.execute(statement, arguments)
        return cursor.fetchall() if cursor.description else []


def database_settings(settings, name):
    """隔離サーバー内で、呼出し先の合成DBだけを切り替える。"""
    return settings | {"SOURCE_SQLSERVER_DATABASE": name}


def require_sql_denial(settings, statement, numbers, arguments=()):
    """SQL Serverが特定の権限不足として拒否したことを確認する。"""
    try:
        execute(settings, statement, arguments)
    except pymssql.Error as error:
        assert error.args[0] in numbers
        return
    raise AssertionError("Expected SQL permission denial")


def safe_failure(error):
    """診断は固定の種類・範囲内のエラー番号だけ。SQL例外本文は返さない。"""
    if isinstance(error, pymssql.Error):
        code = error.args[0] if error.args else None
        if numeric_code(code):
            return f"SQL_DRIVER_{code}"
        return "SQL_DRIVER_FAILURE"
    if isinstance(error, AgentNotReady):
        if error.tls_observation is True:
            return "AGENT_TLS_CERTIFICATE_ERROR"
        if error.tls_observation is False:
            return "AGENT_SESSION_MISSING_NO_CERTIFICATE_ERROR"
        return "AGENT_SESSION_MISSING_LOG_UNAVAILABLE"
    if isinstance(error, CaptureNotReady):
        scanner = (
            "SCAN_SESSION" if error.scanner_present else "NO_SCAN_SESSION"
        )
        if numeric_code(error.scanner_error):
            scanner += f"_ERROR_{error.scanner_error}"
        else:
            scanner += "_NO_ERROR"
        return sibling_probe_summary(error.probe) + "/" + scanner
    if isinstance(error, AssertionError):
        return "ASSERTION_FAILED"
    return "UNEXPECTED_FAILURE"


def database_guid(settings):
    """現在接続している専用DBのService Broker識別子を受け取る。"""
    ((value,),) = execute(
        settings,
        "SELECT CONVERT(varchar(36),service_broker_guid) FROM sys.databases "
        "WHERE database_id=DB_ID()",
    )
    assert re.fullmatch(r"[0-9A-Fa-f-]{36}", value)
    return value


def jobs(settings):
    """共有CDCジョブの識別子と実効設定を値出力なしで保全する。"""
    rows = execute(settings, "EXEC sys.sp_cdc_help_jobs")
    assert len(rows) == 2
    by_kind = {row[1]: row for row in rows}
    assert set(by_kind) == {"capture", "cleanup"}
    assert all(row[0] for row in rows)
    return by_kind


def seed_sibling(settings):
    """DBA事前準備を隔離系だけで再現し、既存captureの番兵を残す。"""
    execute(settings, "CREATE ROLE [fixture_sibling_reader] AUTHORIZATION dbo")
    execute(
        settings,
        "CREATE TABLE dbo.fixture_sibling "
        "(id int NOT NULL PRIMARY KEY, note nvarchar(40) NOT NULL)",
    )
    execute(
        settings,
        "EXEC sys.sp_cdc_enable_table @source_schema=N'dbo',"
        "@source_name=N'fixture_sibling',@capture_instance=%s,"
        "@role_name=%s,@supports_net_changes=0",
        (SIBLING, SIBLING_ROLE),
    )
    execute(settings, "INSERT dbo.fixture_sibling VALUES (1,N'既存番兵')")


def agent_certificate_error(settings):
    """fixtureのAgentログから証明書失敗の有無だけを読み、本文は秘匿する。"""
    try:
        rows = execute(settings, "EXEC sys.sp_readerrorlog 0,2,N'certificate'")
    except pymssql.Error:
        return None
    phrases = (
        "certificate verify failed",
        "certificate chain was issued by an authority that is not trusted",
        "unable to get local issuer certificate",
        "self-signed certificate",
        "hostname mismatch",
    )
    return any(
        isinstance(row[-1], str)
        and any(phrase in row[-1].casefold() for phrase in phrases)
        for row in rows
        if row
    )


def wait_for_agent_session(settings):
    """新規コンテナのAgentが現在のmsdbセッションを記録するまで待つ。"""
    deadline = monotonic() + 30
    while monotonic() < deadline:
        ((session_id,),) = execute(
            settings, "SELECT MAX(session_id) FROM msdb.dbo.syssessions"
        )
        if type(session_id) is int and session_id > 0:
            return
        sleep(1)
    raise AgentNotReady(agent_certificate_error(settings))


def capture_job_active(settings, job_id):
    """対象DB・既知の捕捉ジョブ・現在のAgentセッションだけを観測する。"""
    rows = execute(
        settings,
        "SELECT j.enabled,CASE WHEN a.start_execution_date IS NOT NULL "
        "AND a.stop_execution_date IS NULL THEN 1 ELSE 0 END "
        "FROM msdb.dbo.cdc_jobs c JOIN msdb.dbo.sysjobs j "
        "ON c.job_id=j.job_id "
        "LEFT JOIN msdb.dbo.sysjobactivity a ON a.job_id=j.job_id "
        "AND a.session_id=(SELECT MAX(session_id) FROM msdb.dbo.syssessions) "
        "WHERE c.database_id=DB_ID() AND c.job_type=N'capture' "
        "AND j.job_id=CONVERT(uniqueidentifier,%s)",
        (str(job_id),),
    )
    assert len(rows) == 1 and rows[0][0] == 1
    return rows[0][1] == 1


def ensure_fixture_capture_started(settings, job_id, owned_database_guid):
    """対象の隔離DBに生成した既知の捕捉ジョブだけを一度起動する。"""
    expected = settings["SOURCE_SQLSERVER_DATABASE"]
    assert approved_capture_fixture(
        settings["SOURCE_SQLSERVER_HOST"], expected
    )
    assert execute(settings, "SELECT DB_NAME()") == [(expected,)]
    assert database_guid(settings) == owned_database_guid
    deadline = monotonic() + 5
    while monotonic() < deadline:
        if capture_job_active(settings, job_id):
            return
        sleep(1)
    try:
        execute(settings, "EXEC sys.sp_cdc_start_job @job_type=N'capture'")
    except pymssql.Error as error:
        # 競合による二重起動は、対象ジョブが稼働中と読めた場合だけ許容。
        if error.args[:1] != (22022,) or not capture_job_active(
            settings, job_id
        ):
            raise
        return
    deadline = monotonic() + 15
    while monotonic() < deadline:
        if capture_job_active(settings, job_id):
            return
        sleep(1)
    raise AssertionError


def lsn_status(name):
    """固定SQL式のLSNを、生の値を返さない0/1/NULLに正規化する。"""
    if name not in {"x.start_lsn", "f.minimum_lsn"}:
        raise AssertionError
    return (
        f"CASE WHEN {name} IS NULL THEN NULL "
        f"WHEN DATALENGTH({name})=10 AND "
        f"{name}<>0x00000000000000000000 THEN 1 ELSE 0 END"
    )


def sibling_probe(settings):
    """兄弟captureの行を先に絞り込み、失敗条件を隠さず観測する。"""
    rows = execute(
        settings,
        "SELECT CASE WHEN t.object_id=OBJECT_ID(N'dbo.fixture_sibling',N'U') "
        "THEN 1 ELSE 0 END,"
        "CASE WHEN ct.object_id=OBJECT_ID(%s,N'U') THEN 1 ELSE 0 END,"
        "t.is_tracked_by_cdc,x.has_drop_pending,"
        + lsn_status("x.start_lsn")
        + ","
        + lsn_status("f.minimum_lsn")
        + ",CASE WHEN x.start_lsn=f.minimum_lsn THEN 1 ELSE 0 END "
        "FROM cdc.change_tables x "
        "LEFT JOIN sys.tables t ON t.object_id=x.source_object_id "
        "LEFT JOIN sys.tables ct ON ct.object_id=x.object_id "
        "CROSS APPLY (VALUES (sys.fn_cdc_get_min_lsn(x.capture_instance))) "
        "f(minimum_lsn) WHERE x.capture_instance COLLATE "
        "Latin1_General_100_BIN2=%s",
        ("[cdc].[" + SIBLING + "_CT]", SIBLING),
    )
    if len(rows) != 1:
        return ()
    observation = rows[0]
    if len(observation) != 7:
        return ()
    sentinel = False
    if observation[:2] == (1, 1):
        # 名前・型・IDを照合できた隔離fixtureの変更表だけを読む。
        sentinel = execute(
            settings,
            f"SELECT COUNT_BIG(*) FROM [cdc].[{SIBLING}_CT] "
            "WHERE id=1 AND note=N'既存番兵' AND [__$operation]=2",
        ) == [(1,)]
    return (*observation, sentinel)


def sibling_probe_summary(probe):
    """生のLSNや識別子を含まない、固定の状態語だけに変換する。"""
    if len(probe) != 8:
        return "CAPTURE_CATALOG_NOT_SINGLE"
    src, ct, tracked, pending, catalog, minimum, same, sentinel = probe
    pending_state = (
        "DROP_NONE"
        if pending == 0
        else "DROP_PENDING"
        if pending == 1
        else "DROP_UNKNOWN"
    )

    def init_state(value):
        return "READY" if value == 1 else "NULL" if value is None else "ZERO"

    return "+".join(
        (
            "SOURCE_OK" if src == 1 else "SOURCE_MISMATCH",
            "CT_OK" if ct == 1 else "CT_MISMATCH",
            "TRACKED" if tracked == 1 else "NOT_TRACKED",
            pending_state,
            "CATALOG_" + init_state(catalog),
            "FN_" + init_state(minimum),
            "LSNS_MATCH" if same == 1 else "LSNS_NOT_MATCHED",
            "SENTINEL_CAPTURED"
            if sentinel is True
            else "SENTINEL_NOT_CAPTURED",
        )
    )


def sibling_probe_ready(probe):
    """物理照合・実LSN・番兵を伴う場合だけ、未記録のdropを許容する。"""
    return probe in (
        (1, 1, 1, 0, 1, 1, 1, True),
        (1, 1, 1, None, 1, 1, 1, True),
    )


def wait_for_live_sibling(settings):
    """最大90秒で、元表・変更表・有効LSNと実際の番兵を確認する。"""
    deadline = monotonic() + 90
    probe = ()
    while monotonic() < deadline:
        probe = sibling_probe(settings)
        if sibling_probe_ready(probe):
            return
        sleep(1)
    errors = execute(
        settings,
        "SELECT TOP (1) error_number FROM sys.dm_cdc_errors "
        "ORDER BY entry_time DESC",
    )
    scanner_present = execute(
        settings,
        "SELECT CASE WHEN EXISTS (SELECT 1 FROM sys.dm_cdc_log_scan_sessions "
        "WHERE session_id>0) THEN 1 ELSE 0 END",
    ) == [(1,)]
    raise CaptureNotReady(
        probe, scanner_present, errors[0][0] if len(errors) == 1 else None
    )


def sibling_state(settings):
    """Installerの前後で、別系統のcapture定義と表の行を比較する。"""
    row = execute(
        settings,
        "SELECT capture_instance,source_object_id,object_id,role_name,"
        "supports_net_changes,create_date FROM cdc.change_tables "
        "WHERE capture_instance=%s",
        (SIBLING,),
    )
    assert len(row) == 1
    assert execute(settings, "SELECT id,note FROM dbo.fixture_sibling") == [
        (1, "既存番兵")
    ]
    return row


def put_accounts(master, admin, *, fixture_passwords=None):
    """固定合成ログインを作り、明示した専用ロールだけに所属させる。"""
    if fixture_passwords is not None:
        assert set(fixture_passwords) == {READER, WRITER}
    users = {}
    for login, role in (
        (READER, READER_ROLE),
        (WRITER, WRITER_ROLE),
    ):
        password = (
            "Aa9!" + token_hex(24)
            if fixture_passwords is None
            else fixture_passwords[login]
        )
        execute(master, f"CREATE LOGIN [{login}] WITH PASSWORD = '{password}'")
        execute(admin, f"CREATE USER [{login}] FOR LOGIN [{login}]")
        execute(admin, f"ALTER ROLE [{role}] ADD MEMBER [{login}]")
        users[login] = admin | {
            "SOURCE_SQLSERVER_USER": login,
            "SOURCE_SQLSERVER_PASSWORD": password,
        }
    return users[READER], users[WRITER]


def lsn_range(settings, capture):
    """有効な範囲が準備できるまで、LSNをログに出さず待つ。"""
    ((minimum, maximum),) = execute(
        settings,
        "SELECT sys.fn_cdc_get_min_lsn(%s),sys.fn_cdc_get_max_lsn()",
        (capture,),
    )
    return minimum, maximum


def await_rows(settings, capture, statement, predicate):
    """正しい内容が現れるまでだけ待機し、115秒後に閉じて失敗する。"""
    deadline = monotonic() + 115
    while True:
        minimum, maximum = lsn_range(settings, capture)
        if minimum and minimum != EMPTY_LSN and maximum and minimum <= maximum:
            rows = execute(settings, statement, (minimum, maximum))
            if predicate(rows):
                return minimum, maximum
        if monotonic() >= deadline:
            raise AssertionError(
                "Expected committed CDC rows were not visible"
            )
        sleep(1)


def prove_stream(admin, reader, writer):
    """専用writerの実DML、限定readerの関数、別表への拒否を照合する。"""
    table = FIRST
    target = f"[{SCHEMA}].[{table}]"
    initial = ("SingleSourceFixture", "検証投入")
    revised = "検証更新"
    assert revised != initial[1]
    execute(
        writer,
        f"INSERT {target} ("
        + f"[{PK}],[{LABEL}]"
        + ") VALUES ("
        + "%s,%s"
        + ")",
        initial,
    )
    actual = execute(
        reader,
        f"SELECT [{PK}],[{LABEL}] FROM {target}",
    )
    assert actual == [initial[:2]]
    execute(
        writer,
        f"UPDATE {target} SET [{LABEL}]=%s WHERE [{PK}]=%s",
        (revised, initial[0]),
    )
    execute(writer, f"DELETE {target} WHERE [{PK}]=%s", (initial[0],))
    assert execute(reader, f"SELECT COUNT_BIG(*) FROM {target}") == [(0,)]
    capture = capture_name(table)
    statement = (
        f"SELECT [__$operation],[{PK}],[{LABEL}] "
        f"FROM [cdc].[fn_cdc_get_all_changes_{capture}]"
        "(%s,%s,N'all update old') "
        "ORDER BY [__$start_lsn],[__$seqval],[__$operation]"
    )
    approved_range = await_rows(
        reader,
        capture,
        statement,
        lambda rows: (
            rows
            == [
                (2, initial[0], initial[1]),
                (3, initial[0], initial[1]),
                (4, initial[0], revised),
                (1, initial[0], revised),
            ]
        ),
    )
    sibling_statement = (
        f"SELECT id,note FROM [cdc].[fn_cdc_get_all_changes_{SIBLING}]"
        "(%s,%s,N'all')"
    )
    sibling_range = await_rows(
        admin,
        SIBLING,
        sibling_statement,
        lambda rows: rows == [(1, "既存番兵")],
    )
    for principal in (reader, writer):
        require_sql_denial(
            principal, "SELECT * FROM dbo.fixture_sibling", {229}
        )
        require_sql_denial(
            principal,
            "UPDATE dbo.fixture_sibling SET note=N'変更しない'",
            {229},
        )
        require_sql_denial(principal, sibling_statement, {229}, sibling_range)
        require_sql_denial(
            principal, "CREATE TABLE dbo.fixture_forbidden (id int)", {262}
        )
        require_sql_denial(
            principal,
            "EXEC sys.sp_cdc_enable_table @source_schema=%s,"
            "@source_name=%s,@capture_instance=N'fixture_forbidden_v1',"
            "@role_name=%s,@supports_net_changes=0",
            {229, 22904},
            (SCHEMA, table, READER_ROLE),
        )
    assert execute(
        admin,
        "SELECT COUNT_BIG(*) FROM cdc.change_tables "
        "WHERE capture_instance=N'fixture_forbidden_v1'",
    ) == [(0,)]
    require_sql_denial(reader, f"DELETE FROM {target}", {229})
    require_sql_denial(writer, statement, {229}, approved_range)


def capture_name(table):
    """合成表の識別子だけから一時capture名を得る。"""
    assert table in TABLES
    return f"{SCHEMA}_{table}"


def prepare_selected_fixture(admin, guid):
    """所有確認済みの一時DBに新規合成表と狭いロールを作る。"""
    assert admin["SOURCE_SQLSERVER_HOST"] == "localhost"
    assert admin["SOURCE_SQLSERVER_DATABASE"] == DATABASE
    assert execute(admin, "SELECT DB_NAME()") == [(DATABASE,)]
    assert database_guid(admin) == guid
    execute(admin, f"CREATE SCHEMA [{SCHEMA}] AUTHORIZATION dbo")
    execute(admin, f"CREATE ROLE [{READER_ROLE}] AUTHORIZATION dbo")
    execute(admin, f"CREATE ROLE [{WRITER_ROLE}] AUTHORIZATION dbo")
    for table in TABLES:
        target = f"[{SCHEMA}].[{table}]"
        execute(
            admin,
            f"CREATE TABLE {target} ([{PK}] nvarchar(100) NOT NULL "
            f"PRIMARY KEY, [{LABEL}] nvarchar(100) NULL)",
        )
        execute(
            admin,
            "EXEC sys.sp_cdc_enable_table @source_schema=%s,"
            "@source_name=%s,@capture_instance=%s,@role_name=%s,"
            "@supports_net_changes=0",
            (SCHEMA, table, capture_name(table), READER_ROLE),
        )
        execute(admin, f"GRANT SELECT ON OBJECT::{target} TO [{READER_ROLE}]")
        execute(
            admin,
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::{target} "
            f"TO [{WRITER_ROLE}]",
        )


def main():
    """既存の分離runnerと所有ラベルを通したSQL契約試験を実行する。"""
    from cdc_infrastructure_acceptance import (
        hosted_fixture,
        prepare_sql,
        require_sql_fixture,
    )

    environment = dict(os.environ)
    if environment.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        assert environment.get("GITHUB_REF") == "refs/heads/main"
        assert environment.get("GITHUB_WORKFLOW_REF", "").casefold() == (
            "hiromura16/lakehouse-foundation-r/.github/workflows/"
            "sqlserver.yml@refs/heads/main"
        )
        # 手動のSQL専用runnerにも同じrepo/Linux環境の検査を適用。
        environment["GITHUB_EVENT_NAME"] = "push"
    assert hosted_fixture(environment)
    assert len(sys.argv) == 4
    stage, port, site = sys.argv[1:]
    require_sql_fixture(site, port)
    passwords = {role: "Aa9!" + token_hex(24) for role in (READER, WRITER)}
    admin, reader, writer, sibling, capture_jobs = prepare_sql(
        Path(stage), port, passwords, seed=False
    )
    prove_stream(admin, reader, writer)
    assert sibling_state(admin) == sibling and jobs(admin) == capture_jobs
    print("CDC_SYNTHETIC_SOURCE_ACL_AND_SQL_STREAM=PASS", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("CDC_SQL_CONTRACT_ERROR=" + safe_failure(error), file=sys.stderr)
        raise SystemExit(1) from None
