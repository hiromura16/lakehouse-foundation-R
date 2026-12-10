"""同一リポジトリの一時runnerだけでCDC基盤の実ソースと復旧を検査する。"""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace

import pymssql
from cdc_contract_acceptance import (
    EXPECTED_MAJOR,
    READER,
    SIBLING,
    WRITER,
    database_guid,
    database_settings,
    ensure_fixture_capture_started,
    execute,
    jobs,
    lsn_range,
    prepare_selected_fixture,
    put_accounts,
    require_sql_denial,
    safe_failure,
    seed_sibling,
    sibling_state,
    wait_for_agent_session,
    wait_for_live_sibling,
)
from cdc_infrastructure_evidence import (
    CDC_CATALOGS,
    DATABASE,
    FIRST,
    FIXTURE_IDS,
    LABEL,
    PK,
    SCHEMA,
    SQL_CATALOG_FIXTURE_READER,
    TABLES,
    FixtureError,
    allows_catalog_fixture,
    assert_events,
    catalog_fixture_grants,
    check,
    console_receipt,
    decode_events,
    exact_fixture_catalog_acl,
    fixture_acl_baseline,
    fixture_catalog_acl_matches,
    high_receipt,
    patched_runtime,
    persisted,
    poll,
    prepare_and_start_worker,
    process_argv_rows,
    typed_payload,
    worker_receipt,
)
from cdc_infrastructure_rest_probe import FIELDS as REST_FIELDS
from cdc_infrastructure_rest_probe import PREFIX as REST_RECEIPT_PREFIX
from cdc_infrastructure_secret_gate import (
    GuardedText,
    SecretAudit,
    SyntheticSecretFound,
)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from cdc_infrastructure import (  # noqa: E402
    BOOTSTRAP,
    BROKER_NATIVE,
    broker_ready,
    describe_selected_topics,
    hosted_fixture,
    load_table_config,
    read_settings,
    topic_contract,
)
from cdc_infrastructure_images import (  # noqa: E402
    CDC_INFRA_PROJECT,
    local_tag,
)
from cdc_infrastructure_records import (  # noqa: E402
    LIMIT,
    RecordProofError,
    framed_digest,
    read_arguments,
)
from cdc_namespace_config import (  # noqa: E402
    LEGACY_NAMESPACE,
    namespace_environment,
)

from tests.integration.generic_cdc.initial_status import (  # noqa: E402
    CONNECT_IMAGE,
    connect_plugin,
    runtime_evidence,
    version_evidence,
)

PROJECT = CDC_INFRA_PROJECT
PREFIX = LEGACY_NAMESPACE.data_prefix
CONNECTOR = PREFIX + "-sqlserver"
SQL_ALIAS = "cdc-infrastructure-sql"
BROKER = "cdc-infrastructure-broker"
CONNECT = "cdc-infrastructure-connect"
DOCKER = ("docker", "--context", "default")
HISTORY = PREFIX + "-schema-history"
PRIMARY_TOPIC = f"{PREFIX}.{DATABASE}.{SCHEMA}.{FIRST}"
ACTIVE_SECRET_AUDIT = None


def captured_run(
    args, *, surface="stdout_match", component="fixture_subprocess", **kwargs
):
    """この合成ハーネスが起動・受領したプロセスだけを監査する。"""
    gate = ACTIVE_SECRET_AUDIT
    if gate:
        gate.inspect("subprocess_argument_match", args, component)
        gate.inspect(
            "environment_match", kwargs.get("env", os.environ), component
        )
    result = subprocess.run(args, **kwargs)  # noqa: S603
    if gate:
        gate.inspect(surface, result.stdout or b"", component)
        error = result.stderr or b""
        if surface in ("connect_log_match", "container_log_match"):
            gate.inspect(surface, error, component)
        gate.inspect("stderr_match", error, component)
    return result


def command(
    args,
    *,
    seconds=25,
    classify=None,
    surface="stdout_match",
    component="fixture_subprocess",
    environment=None,
):
    """成功したコマンドのstdoutのみ利用し、生のエラーは表示しない。"""
    result = captured_run(
        args,
        surface=surface,
        component=component,
        cwd=ROOT,
        check=False,
        capture_output=True,
        timeout=seconds,
        env=os.environ.copy() if environment is None else environment,
    )
    if result.returncode:
        raise FixtureError(
            classify(result.stderr) if classify else "COMMAND_FAILED"
        )
    return result.stdout


def stage(name):
    """固定の段階名だけ可視化し、次へ到達したことを明らかにする。"""
    print(f"CDC_INFRA_PHASE={name}", flush=True)


def hosted():
    """許可した同repoの使い捨てrunnerだけがSQLへ接続する。"""
    if not hosted_fixture(os.environ):
        raise FixtureError("CDC_INFRA_HOSTED_ONLY")


def archives(directory):
    """安全なダイジェスト3種類の証拠だけを受け取る。"""
    check(directory.is_dir())
    found = {}
    for kind in ("kafka",):
        body = json.loads((directory / (kind + ".json")).read_bytes())
        expected = {
            key: body[key] for key in ("archive_sha256", "manifest", "config")
        }
        check(
            all(
                isinstance(value, str)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", value)
                for value in expected.values()
            )
        )
        found[kind] = expected
    return found


def image_tag(kind, evidence):
    """この試験でだけ生成するアーカイブ由来のローカル別名。"""
    return local_tag(kind, "ci", evidence["config"])


def verified_loaded_image(ref, evidence):
    """検証済みarchiveが結ぶmanifestを、指定CPUのローカル像と照合。"""
    command(
        (
            sys.executable,
            "scripts/cdc_infrastructure_images.py",
            "inspect-local",
            ref,
            "--manifest",
            evidence["manifest"],
        )
    )


def verify_images(found):
    """検証済みOCIのmanifestを別名から読み出せることを確認。"""
    for kind, evidence in found.items():
        verified_loaded_image(image_tag(kind, evidence), evidence)


def restore_images(directory, found):
    """固定された合成タグのみ削除し、元の検証済みtarだけから読み戻す。"""
    for kind, evidence in found.items():
        tag = image_tag(kind, evidence)
        original = local_tag(kind, "archive")
        verified_loaded_image(tag, evidence)
        verified_loaded_image(original, evidence)
        command((*DOCKER, "image", "rm", tag, original))
        result = captured_run(
            (
                *DOCKER,
                "image",
                "inspect",
                "--platform",
                "linux/amd64",
                evidence["manifest"],
            ),
            capture_output=True,
            timeout=15,
            check=False,
        )
        check(result.returncode != 0)
        oci = directory / f"{kind}.tar"
        command(
            (
                sys.executable,
                "scripts/cdc_infrastructure_images.py",
                "archive",
                str(oci),
                "--sha256",
                evidence["archive_sha256"][7:],
                "--manifest",
                evidence["manifest"],
                "--config",
                evidence["config"],
            ),
            seconds=150,
        )
        command((*DOCKER, "image", "load", "--input", str(oci)), seconds=180)
        verified_loaded_image(original, evidence)
        command((*DOCKER, "image", "tag", original, tag))
    verify_images(found)


def require_sql_fixture(site, port):
    """runnerの所有する固定SQLコンテナだけを接続前に受け入れる。"""
    output = command(
        (
            *DOCKER,
            "inspect",
            "--type",
            "container",
            "--format",
            "{{json .State.Running}}\n{{json .Config.Image}}\n"
            "{{json (index .Config.Labels "
            '"io.foundation-r.cdc-infrastructure.sql-fixture")}}',
            site,
        )
    )
    fields = [json.loads(item) for item in output.splitlines()]
    binding = command((*DOCKER, "port", site, "1433/tcp")).decode().strip()
    if not allows_catalog_fixture(fields, binding, site, port):
        raise FixtureError("SQL_FIXTURE_OWNERSHIP_UNVERIFIED")


def grant_fixture_catalog(admin, reader, guid):
    """使い捨てDBでのみ、専用readerの2つのメタデータ読み取りを許す。"""
    if (
        admin["SOURCE_SQLSERVER_HOST"] != "localhost"
        or admin["SOURCE_SQLSERVER_DATABASE"] != DATABASE
        or reader["SOURCE_SQLSERVER_DATABASE"] != DATABASE
        or reader["SOURCE_SQLSERVER_USER"] != READER
        or READER != SQL_CATALOG_FIXTURE_READER
        or database_guid(admin) != guid
        or execute(admin, "SELECT DB_NAME()") != [(DATABASE,)]
        or execute(reader, "SELECT DB_NAME(),USER_NAME()")
        != [(DATABASE, READER)]
    ):
        raise FixtureError("SQL_CATALOG_FIXTURE_SCOPE_UNVERIFIED")
    if metadata_receipt(reader) != ["DENIED", "DENIED", "READABLE"]:
        raise FixtureError("SQL_CATALOG_BASELINE_CHANGED")

    def reader_acl():
        """直接DBのCONNECTとobject-levelの付与を区別した固定列。"""
        return execute(
            admin,
            "SELECT CASE WHEN class=1 THEN OBJECT_SCHEMA_NAME(major_id) END,"
            "CASE WHEN class=1 THEN OBJECT_NAME(major_id) END,"
            "class,major_id,minor_id,state,permission_name "
            "FROM sys.database_permissions "
            "WHERE grantee_principal_id=DATABASE_PRINCIPAL_ID(%s)",
            (READER,),
        )

    before = reader_acl()
    baseline = fixture_acl_baseline(before)
    if baseline is None:
        raise FixtureError("SQL_CATALOG_FIXTURE_ACL_BASELINE_UNEXPECTED")
    print("CDC_INFRA_CATALOG_BASELINE=" + baseline, flush=True)
    ids = execute(
        admin,
        "SELECT OBJECT_ID(N'[cdc].[change_tables]'),"
        "OBJECT_ID(N'[cdc].[captured_columns]')",
    )
    granted = exact_fixture_catalog_acl(ids[0]) if len(ids) == 1 else None
    if granted is None:
        raise FixtureError("SQL_CATALOG_FIXTURE_OBJECTS_UNVERIFIED")
    for statement in catalog_fixture_grants():
        execute(admin, statement)
    if not fixture_catalog_acl_matches(before, reader_acl(), granted):
        raise FixtureError("SQL_CATALOG_FIXTURE_ACL_DELTA_MISMATCH")
    if metadata_receipt(reader) != ["READABLE"] * len(CDC_CATALOGS):
        raise FixtureError("SQL_CATALOG_FIXTURE_SELECT_UNVERIFIED")


def require_reader_write_and_sibling_denial(admin, reader):
    """カタログが見えても別表と変更内容・合成選定表のDMLには届かない。"""
    require_sql_denial(
        reader, "SELECT TOP (0) * FROM dbo.fixture_sibling", {229}
    )
    require_sql_denial(
        reader, f"SELECT TOP (0) * FROM [cdc].[{SIBLING}_CT]", {229}
    )
    sibling_bounds = lsn_range(admin, SIBLING)
    require_sql_denial(
        reader,
        f"SELECT id FROM [cdc].[fn_cdc_get_all_changes_{SIBLING}]"
        "(%s,%s,N'all')",
        {229},
        sibling_bounds,
    )
    roles = execute(
        reader,
        "SELECT IS_SRVROLEMEMBER(N'sysadmin'),IS_MEMBER(N'db_owner'),"
        "IS_MEMBER(N'db_datareader'),IS_MEMBER(N'db_datawriter')",
    )
    check(roles == [(0, 0, 0, 0)])
    for table in TABLES:
        target = f"{SCHEMA}.{table}"
        check(
            execute(
                reader,
                "SELECT HAS_PERMS_BY_NAME(%s,N'OBJECT',N'INSERT'),"
                "HAS_PERMS_BY_NAME(%s,N'OBJECT',N'UPDATE'),"
                "HAS_PERMS_BY_NAME(%s,N'OBJECT',N'DELETE')",
                (target, target, target),
            )
            == [(0, 0, 0)]
        )
    primary = f"[{SCHEMA}].[{FIRST}]"
    for statement in (
        f"INSERT {primary} (fixture_id) SELECT N'synthetic' WHERE 1=0",
        f"UPDATE {primary} SET fixture_label=NULL WHERE 1=0",
        f"DELETE FROM {primary} WHERE 1=0",
    ):
        require_sql_denial(reader, statement, {229})


def fixture_generation(table):
    """各合成表にだけ異なる再現可能な捕捉世代印を割り当てる。"""
    check(table in TABLES)
    digest = hashlib.sha256(
        f"synthetic-capture-v1:{DATABASE}:{SCHEMA}:{table}".encode("ascii")
    ).hexdigest()
    return f"capture-{digest}"


def write_fixture_selection(path, tables):
    """許可済みの合成選定だけを新規・モード0600で記録する。"""
    check(tuple(tables) in {(FIRST,), TABLES})
    value = {
        "schema_version": 1,
        "source": {"database": DATABASE},
        "tables": [
            {
                "schema": SCHEMA,
                "table": table,
                "enabled": True,
                "primary_key": [PK],
                "current_state": True,
                "capture_generation": fixture_generation(table),
            }
            for table in sorted(tables)
        ],
    }
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(
        os.open(path, flags, 0o600), "w", encoding="utf-8"
    ) as stream:
        json.dump(value, stream, sort_keys=True)


def prepare_sql(directory, port, fixture_passwords, *, seed=True):
    """段階2のDBA入口と、別系統の番兵を同じ一時SQLだけで利用する。"""
    master = {
        "SOURCE_SQLSERVER_HOST": "localhost",
        "SOURCE_SQLSERVER_PORT": port,
        "SOURCE_SQLSERVER_DATABASE": "master",
        "SOURCE_SQLSERVER_USER": "sa",
        "SOURCE_SQLSERVER_PASSWORD": (directory / "fixture.env")
        .read_text()
        .splitlines()[0]
        .split("=", 1)[1],
        "SOURCE_SQLSERVER_CA_FILE": str(directory / "ca.pem"),
    }

    def probe_sql():
        """接続初期化中だけ一時SQLの肯定応答を待つ。"""
        try:
            return execute(master, "SELECT 1")
        except pymssql.Error:
            return []

    stage("SQL_LOOPBACK_TLS")
    poll(probe_sql, lambda rows: rows == [(1,)], seconds=90)
    stage("SQL_SERVER_VERSION")
    check(
        execute(
            master, "SELECT CONVERT(int,SERVERPROPERTY('ProductMajorVersion'))"
        )
        == [(EXPECTED_MAJOR,)]
    )
    stage("SQL_CREATE_OWN_FIXTURE")
    execute(master, f"CREATE DATABASE [{DATABASE}]")
    admin = database_settings(master, DATABASE)
    guid = database_guid(admin)
    stage("SQL_ENABLE_FIXTURE_CDC")
    execute(admin, "EXEC sys.sp_cdc_enable_db")
    stage("SQL_AGENT_SESSION")
    wait_for_agent_session(master)
    stage("SQL_SYNTHETIC_SIBLING_AND_JOBS")
    seed_sibling(admin)
    original_jobs = jobs(admin)
    stage("SQL_OWN_CAPTURE_JOB")
    ensure_fixture_capture_started(admin, original_jobs["capture"][0], guid)
    stage("SQL_SIBLING_CAPTURE_SENTINEL")
    wait_for_live_sibling(admin)
    old = sibling_state(admin)
    stage("SQL_PROVISION_SELECTED_SYNTHETIC_TABLES")
    prepare_selected_fixture(admin, guid)
    stage("SQL_LIMITED_FIXTURE_ACCOUNTS")
    reader, writer = put_accounts(
        master, admin, fixture_passwords=fixture_passwords
    )
    check(reader["SOURCE_SQLSERVER_USER"] == READER)
    stage("SQL_ISOLATED_CATALOG_SELECT")
    grant_fixture_catalog(admin, reader, guid)
    stage("SQL_CATALOG_DML_AND_SIBLING_DENIAL")
    require_reader_write_and_sibling_denial(admin, reader)
    if seed:
        stage("SQL_INSERT_AND_READ_SELECTED_SYNTHETIC_ROWS")
        for table in TABLES:
            target = f"[{SCHEMA}].[{table}]"
            execute(
                writer,
                f"INSERT {target} ([{PK}],[{LABEL}]) VALUES (%s,%s)",
                (FIXTURE_IDS[0], "cdc-infrastructure snapshot"),
            )
            check(
                execute(reader, f"SELECT [{PK}] FROM {target}")
                == [(FIXTURE_IDS[0],)],
                "SQL_LIMITED_READER_SNAPSHOT_ROW_MISSING",
            )
    return admin, reader, writer, old, original_jobs


def write_primary(writer, action, identifier, label=None):
    """許可された1表の合成キーだけを書き込み、外部データには触れない。"""
    check(identifier in FIXTURE_IDS)
    target = f"[{SCHEMA}].[{FIRST}]"
    if action == "insert":
        return execute(
            writer,
            f"INSERT {target} (fixture_id,fixture_label) VALUES (%s,%s)",
            (identifier, label),
        )
    if action == "update":
        return execute(
            writer,
            f"UPDATE {target} SET fixture_label=%s WHERE fixture_id=%s",
            (label, identifier),
        )
    check(action == "delete")
    return execute(
        writer, f"DELETE FROM {target} WHERE fixture_id=%s", (identifier,)
    )


def create_env(
    directory,
    reader,
    found,
    trust_password,
    *,
    poc=False,
    secret_directory=None,
):
    """秘密を標準出力やconnectorのJSONに入れず、専用ファイルに置く。"""
    env = directory / "cdc-infrastructure.env"
    secret_directory = secret_directory or directory
    properties = secret_directory / "cdc-infrastructure-sql.properties"
    truststore = secret_directory / "cdc-infrastructure-private.p12"
    properties.write_text(
        f"user={reader['SOURCE_SQLSERVER_USER']}\n"
        f"password={reader['SOURCE_SQLSERVER_PASSWORD']}\n"
        + ("" if poc else f"truststorePassword={trust_password}\n"),
        encoding="ascii",
    )
    properties.chmod(0o600)
    inputs = (properties,)
    if not poc:
        inputs += (truststore,)
        # パスワードは一時ファイルに置き、keytoolの引数やログに値を渡さない。
        password_file = directory / "keytool-pass"
        password_file.write_text(trust_password + "\n", encoding="ascii")
        password_file.chmod(0o600)
        try:
            command(
                (
                    "keytool",
                    "-importcert",
                    "-noprompt",
                    "-alias",
                    "cdc-infrastructure-sql-ca",
                    "-file",
                    str(directory / "ca.pem"),
                    "-keystore",
                    str(truststore),
                    "-storetype",
                    "PKCS12",
                    "-storepass:file",
                    str(password_file),
                ),
            )
        finally:
            password_file.unlink()
        truststore.chmod(0o600)
    if any(path.stat().st_uid != 1001 for path in inputs):
        # GitHub-hostedのこの2合成ファイルだけ。daemon設定には触れない。
        command(
            (
                "sudo",
                "-n",
                "chown",
                "1001:1001",
                *map(str, inputs),
            )
        )
    cluster = (
        command(
            (
                *DOCKER,
                "run",
                "--rm",
                "--pull=never",
                "--network",
                "none",
                "--entrypoint",
                "/opt/kafka/bin/kafka-storage.sh",
                image_tag("kafka", found["kafka"]),
                "random-uuid",
            )
        )
        .decode()
        .strip()
        .splitlines()[-1]
    )
    check(re.fullmatch(r"[A-Za-z0-9_-]{22}", cluster) is not None)
    data = {
        "CDC_INFRA_KAFKA_IMAGE": image_tag("kafka", found["kafka"]),
        "CDC_INFRA_CLUSTER_ID": cluster,
        "CDC_INFRA_SQL_HOST": SQL_ALIAS,
        "CDC_INFRA_SQL_PORT": "1433",
        "CDC_INFRA_SQL_DATABASE": DATABASE,
        "CDC_INFRA_SQL_PROPERTIES_FILE": str(properties),
        "CDC_INFRA_SQL_TRUST_SERVER_CERTIFICATE": "true" if poc else "false",
    }
    if not poc:
        data.update(
            CDC_INFRA_SQL_CERT_HOST="localhost",
            CDC_INFRA_TRUSTSTORE_FILE=str(truststore),
        )
    env.write_text("".join(f"{key}={value}\n" for key, value in data.items()))
    env.chmod(0o600)
    return env


class Runtime:
    """一致を検査した固定projectの、runner所有の隔離環境だけを扱う。"""

    def __init__(
        self,
        private,
        site,
        found,
        *,
        poc=False,
        namespace=LEGACY_NAMESPACE,
    ):
        self.private = private
        self.namespace = namespace
        self.config_root = None
        self.table_file = private.with_name("cdc-transport-tables.json")
        self.state = private.with_name("cdc-infrastructure-state-receipt.json")
        self.oci_receipt = None
        self.site = site
        self.cli_env = os.environ | {
            f"CDC_INFRA_{kind.upper()}_CI_IMAGE_{item.upper()}": evidence[item]
            for kind, evidence in found.items()
            for item in ("config", "manifest")
        }
        self.network = namespace.resource_prefix + "_sql_egress"
        self.attached = False
        self.stack = (
            *DOCKER,
            "compose",
            "-f",
            "compose.cdc.infrastructure.yaml",
            *(
                ()
                if poc
                else ("-f", "compose.cdc.infrastructure.verified-tls.yaml")
            ),
            "--env-file",
            str(private),
            "--project-name",
            namespace.compose_project,
            "--profile",
            "cdc-infrastructure",
        )

    def compose(
        self,
        *args,
        seconds=60,
        classify=None,
        surface="stdout_match",
        component="fixture_subprocess",
    ):
        """公開しないstdout経由でComposeの結果を検査する。"""
        return command(
            (*self.stack, *args),
            environment=os.environ.copy()
            | namespace_environment(self.namespace),
            seconds=seconds,
            classify=classify,
            surface=surface,
            component=component,
        )

    def contract(self, action, *, expect=None, seconds=150):
        """本体入口を通り、機密無しの固定拒否だけを証拠にする。"""
        options = ()
        if action in {"topics", "register"}:
            options = ("--initialize",)
        elif action in {"check", "check-broker", "capture-state"}:
            options = ("--state-receipt", str(self.state))
        if self.oci_receipt:
            options += ("--oci-receipt", str(self.oci_receipt))
        audit = ACTIVE_SECRET_AUDIT
        check(audit is not None)
        markers = [marker.decode("ascii") for marker in audit.markers]
        result = captured_run(
            (
                sys.executable,
                str(
                    Path(__file__).with_name(
                        "cdc_infrastructure_rest_probe.py"
                    )
                ),
                "--env-file",
                str(self.private),
                "--table-config",
                str(self.table_file),
                *options,
                action,
            ),
            cwd=ROOT,
            check=False,
            capture_output=True,
            timeout=seconds,
            env=self.cli_env,
            input=json.dumps(
                {
                    "reader": markers[0],
                    "writer": markers[1],
                    "trust": markers[2] if len(markers) == 3 else None,
                }
            ).encode("ascii"),
        )
        lines = result.stderr.decode("utf-8", errors="replace").splitlines()
        check(lines and lines[-1].startswith(REST_RECEIPT_PREFIX))
        audit.merge_contract_receipt(
            json.loads(lines.pop().removeprefix(REST_RECEIPT_PREFIX)),
            REST_FIELDS,
        )
        output = "\n".join(lines).strip()
        fixed = re.fullmatch(r"(?:ERROR: )?([A-Z][A-Z_]{2,65})", output)
        if expect is not None:
            check(result.returncode != 0 and fixed and fixed[1] == expect)
        elif result.returncode:
            if fixed:
                print(f"CDC_INFRA_CONTRACT_ERROR={fixed[1]}", flush=True)
            raise FixtureError("CONTRACT_COMMAND_FAILED")
        return result.stdout

    def select_offline(self, directory, found):
        """保持した正しいOCIの証跡と別名にのみ切り替える。"""
        receipt = self.private.with_name("cdc-infrastructure-oci-receipt.json")
        evidence = {}
        loaded = self.private.read_text().splitlines()
        for kind, record in found.items():
            original = image_tag(kind, record)
            alias = local_tag(kind, "oci", record["config"])
            loaded = [
                line.replace("=" + original, "=" + alias) for line in loaded
            ]
            evidence[kind] = record | {"path": str(directory / f"{kind}.tar")}
            command((*DOCKER, "image", "tag", original, alias))
        self.private.write_text("\n".join(loaded) + "\n")
        with receipt.open("x") as stream:
            json.dump(evidence, stream)
        receipt.chmod(0o600)
        self.oci_receipt = receipt
        self.cli_env = os.environ.copy()

    def started(self, service):
        """対象外コンテナの同一ID・開始時刻が変わらないことを観測する。"""
        check(service in (BROKER, CONNECT))
        container = self.compose("ps", "-q", service).decode().strip()
        check(re.fullmatch(r"[0-9a-f]{64}", container) is not None)
        mark = (
            command(
                (
                    *DOCKER,
                    "inspect",
                    "--type",
                    "container",
                    "--format",
                    "{{.State.StartedAt}}",
                    container,
                )
            )
            .decode()
            .strip()
        )
        check(re.fullmatch(r"[0-9TZ:.+-]+", mark) is not None)
        return container, mark

    def attach(self):
        """新規合成SQLだけを、Connectの専用ネットワークに追加する。"""
        command(
            (
                *DOCKER,
                "network",
                "connect",
                "--alias",
                SQL_ALIAS,
                self.network,
                self.site,
            )
        )
        self.attached = True

    def check_connect_logs(self, checkpoint, *, container=None):
        """消える可能性のある所有workerのログと状態を直前に照合する。"""
        if container is None:
            container = (
                self.compose("ps", "--all", "-q", CONNECT).decode().strip()
            )
        if not container:
            return
        check(re.fullmatch(r"[0-9a-f]{64}", container) is not None)
        fields = (
            '{{index .Config.Labels "com.docker.compose.project"}} '
            '{{index .Config.Labels "com.docker.compose.service"}} '
            "{{.State.Status}}"
        )
        state = (
            command(
                (
                    *DOCKER,
                    "inspect",
                    "--type",
                    "container",
                    "--format",
                    fields,
                    container,
                )
            )
            .decode()
            .split()
        )
        check(
            len(state) == 3
            and state[:2] == [self.namespace.compose_project, CONNECT]
        )
        command(
            (*DOCKER, "logs", container),
            surface="connect_log_match",
            component="connect",
        )
        ACTIVE_SECRET_AUDIT.connect_logs_seen(checkpoint, state[2])

    def down(self, *, volumes=False):
        """ホストやincumbentに触れず、この環境で作った範囲だけを片付ける。"""
        if self.attached:
            command(
                (*DOCKER, "network", "disconnect", self.network, self.site)
            )
            self.attached = False
        args = ("--volumes",) if volumes else ()
        self.compose("down", *args)

    def initialize_smoke_topics(self):
        """実brokerの空一覧とConnect起動前のtopic一式を照合する。"""

        def connector_absent():
            return not self.compose("ps", "--all", "--quiet", CONNECT).strip()

        def query_broker(program, args):
            check(
                (program, args)
                in (
                    ("metadata-quorum", ["describe", "--status"]),
                    ("topics", ["--list"]),
                ),
                "CDC_SMOKE_BROKER_PROBE_COMMAND",
            )
            try:
                output = self.compose(
                    "exec",
                    "-T",
                    BROKER,
                    "/opt/kafka/bin/kafka-" + program + ".sh",
                    "--bootstrap-server",
                    self.namespace.bootstrap,
                    *args,
                )
            except FixtureError as error:
                if str(error) != "COMMAND_FAILED":
                    raise
                return 1, "", ""
            return 0, output.decode("utf-8"), ""

        probe = SimpleNamespace(
            broker=query_broker,
            namespace=self.namespace,
            values={"CLUSTER_ID": read_settings(self.private)["CLUSTER_ID"]},
        )
        check(connector_absent(), "CDC_SMOKE_CONNECT_EXISTS_BEFORE_TOPICS")
        poll(lambda: broker_ready(probe), bool, seconds=60)
        check(
            not (describe_selected_topics(probe) - BROKER_NATIVE),
            "CDC_SMOKE_BROKER_NOT_EMPTY",
        )
        self.contract("topics")
        check(
            describe_selected_topics(probe) - BROKER_NATIVE
            == set(
                topic_contract(
                    load_table_config(self.table_file), self.namespace
                )
            ),
            "CDC_SMOKE_REQUIRED_TOPICS_BEFORE_CONNECT",
        )
        check(connector_absent(), "CDC_SMOKE_CONNECT_EXISTS_AFTER_TOPICS")
        stage("CDC_SMOKE_EMPTY_BROKER_PRECREATION_VERIFIED")

    def up(self, *, pristine, before_register=None, smoke_topics=False):
        """復旧時にはtopicやconnectorを新規に設定し直さない。"""
        self.compose("up", "-d", "--pull", "never", BROKER)

        def preflight():
            if pristine and smoke_topics:
                self.initialize_smoke_topics()
            else:
                self.contract("topics" if pristine else "check-broker")

        # 復旧時に既存connectorが直ちにSQLへ接続する前に証跡と経路を確認。
        prepare_and_start_worker(
            self.compose,
            preflight,
            self.attach,
            CONNECT,
        )
        self.check_connect_logs(
            "before_register" if pristine else "after_archive_start"
        )
        if before_register:
            before_register()
        self.contract("register" if pristine else "check")

    def exercise_failed_start(self):
        """入口で終了する合成workerだけを削除し、正規データへ触れさせない。"""
        self.compose("up", "-d", "--pull", "never", BROKER)
        self.contract("check-broker")
        broker = self.started(BROKER)
        extra = self.private.with_name("cdc-infrastructure-failed-start.yaml")
        with extra.open("x", encoding="utf-8") as stream:
            stream.write(
                "services:\n"
                "  cdc-infrastructure-connect:\n"
                '    entrypoint: ["/bin/sh", "-c", "exit 42"]\n'
            )
        extra.chmod(0o600)
        prefix = (
            *self.stack,
            "-f",
            str(extra),
        )
        # 正常なcomposeのworkerとは別のfixture-only定義。同じ承認済みimageで
        # 開始直後に終了し、本物のconnectorやSQL connectionsを開始しない。
        command(
            (*prefix, "up", "-d", "--no-deps", "--pull", "never", CONNECT),
            seconds=75,
        )
        owned = self.compose("ps", "--all", "-q", CONNECT).decode().strip()
        check(re.fullmatch(r"[0-9a-f]{64}", owned) is not None)

        def failed():
            """対象の所有ラベルと実終了状態をraw logなしで確認。"""
            fields = (
                '{{index .Config.Labels "com.docker.compose.project"}} '
                '{{index .Config.Labels "com.docker.compose.service"}} '
                "{{.State.Status}} {{.State.ExitCode}}"
            )
            seen = (
                command(
                    (
                        *DOCKER,
                        "inspect",
                        "--type",
                        "container",
                        "--format",
                        fields,
                        owned,
                    )
                )
                .decode()
                .split()
            )
            check(len(seen) == 4 and seen[:2] == [PROJECT, CONNECT])
            return seen[2:]

        poll(failed, lambda state: state == ["exited", "42"], seconds=20)
        self.check_connect_logs(
            "before_failed_worker_removal", container=owned
        )
        command((*DOCKER, "rm", owned))
        check(self.started(BROKER) == broker)
        self.contract("check-broker")

    def rest(self, resource):
        """固定されたループバックの読み取り専用RESTへ問い合わせる。"""
        connector = self.namespace.connector_name
        listener = self.namespace.connect_listener
        check(
            resource
            in (
                "/",
                "/connectors",
                "/connector-plugins",
                f"/connectors/{connector}/config",
                f"/connectors/{connector}/offsets",
                f"/connectors/{connector}/status",
            )
        )
        ACTIVE_SECRET_AUDIT.inspect(
            "rest_request_match",
            f"GET {listener}{resource}",
            "connect",
        )
        return json.loads(
            self.compose(
                "exec",
                "-T",
                CONNECT,
                "curl",
                "-q",
                "--noproxy",
                "*",
                "--max-time",
                "10",
                "-fsS",
                f"{listener}{resource}",
                surface="rest_response_match",
                component="connect",
            )
        )

    def high(self, topic):
        """専用の一partitionに限り、brokerの実終端を求める。"""
        check(
            topic in self.namespace.infrastructure_topics
            or topic
            in {
                self.namespace.data_topic(DATABASE, SCHEMA, table)
                for table in TABLES
            }
        )
        payload = self.compose(
            "exec",
            "-T",
            BROKER,
            "/opt/kafka/bin/kafka-get-offsets.sh",
            "--bootstrap-server",
            self.namespace.bootstrap,
            "--topic",
            topic,
            "--time",
            "latest",
        )
        match = re.fullmatch(
            re.escape(topic) + r":0:([0-9]+)\s*", payload.decode()
        )
        check(match is not None, "CDC_BROKER_HIGH_OUTPUT_UNVERIFIED")
        return int(match[1])

    def state_evidence(self):
        """専用topic実体とschema historyの既存recordを値非公開で照合する。"""
        ids = []
        for topic in (PRIMARY_TOPIC, HISTORY, PREFIX + "-connect-offset"):
            result = self.compose(
                "exec",
                "-T",
                BROKER,
                "/opt/kafka/bin/kafka-topics.sh",
                "--bootstrap-server",
                BOOTSTRAP,
                "--topic",
                topic,
                "--describe",
            ).decode()
            expected = (
                re.escape(topic) + r"\s+TopicId:\s+([A-Za-z0-9_-]{22})(?:\s|$)"
            )
            topics = re.findall(r"\bTopic:\s+" + expected, result)
            check(len(topics) == 1, "CDC_TOPIC_ID_UNVERIFIED")
            ids.extend(topics)
        high = self.high(HISTORY)
        check(0 < high <= LIMIT, "CDC_SCHEMA_HISTORY_HIGH_INVALID")
        records = self.compose(
            "exec",
            "-T",
            BROKER,
            "/opt/kafka/bin/kafka-console-consumer.sh",
            "--bootstrap-server",
            BOOTSTRAP,
            *read_arguments(HISTORY, 0, high),
        )
        try:
            digest = framed_digest(
                records, first=0, count=high, kind="history"
            )
        except RecordProofError as error:
            raise FixtureError(str(error)) from None
        return tuple(ids), digest

    def high_primary(self):
        """試験の固定データtopicの終端だけを照会する。"""
        return self.high(self.namespace.data_topic(DATABASE, SCHEMA, FIRST))

    def prove_all_snapshots(self):
        """合成選定表ごとのschema付きrecordと実配信先を照合する。"""
        for table in TABLES:
            topic = f"{PREFIX}.{DATABASE}.{SCHEMA}.{table}"
            try:
                count = poll(
                    lambda: self.high(topic),
                    lambda number: number > 0,
                    seconds=90,
                )
            except FixtureError as error:
                if str(error) == "OBSERVATION_TIMEOUT":
                    raise FixtureError("SNAPSHOT_BROKER_TOPIC_EMPTY") from None
                raise
            check(count == 1)
            key, sep, body = self.read_data(topic, 1).strip().partition(b"\t")
            check(sep == b"\t")
            identity = typed_payload(json.loads(key))
            record = typed_payload(json.loads(body))
            after = record["after"]
            pk = PK
            expected_columns = {PK, LABEL}
            check(
                identity == {pk: FIXTURE_IDS[0]}
                and record["op"] == "r"
                and record["before"] is None
                and type(after) is dict
                and set(after) == expected_columns
                and after[pk] == FIXTURE_IDS[0]
                and record["source"]["db"] == DATABASE
                and record["source"]["schema"] == SCHEMA
                and record["source"]["table"] == table
            )

    def events(self, count):
        """決めた合成topicを順序付きで読み戻し、生payloadは公開しない。"""
        topic = self.namespace.data_topic(DATABASE, SCHEMA, FIRST)
        return decode_events(self.read_data(topic, count), count)

    def read_data(self, topic, count):
        """明示した合成topicの実データを閉じたrunner内だけで取得。"""
        check(1 <= count <= 32)
        return self.compose(
            "exec",
            "-T",
            BROKER,
            "/opt/kafka/bin/kafka-console-consumer.sh",
            "--bootstrap-server",
            self.namespace.bootstrap,
            "--topic",
            topic,
            "--partition",
            "0",
            "--offset",
            "earliest",
            "--max-messages",
            str(count),
            "--timeout-ms",
            "15000",
            "--formatter-property",
            "print.key=true",
            "--formatter-property",
            "print.value=true",
            classify=console_receipt,
        )

    def offsets(self):
        """LSN付きの永続オフセットが実際に復元できることを照合する。"""
        connector = self.namespace.connector_name
        offsets = self.rest(f"/connectors/{connector}/offsets")["offsets"]
        check(type(offsets) is list and len(offsets) <= 1)
        if offsets:
            saved = offsets[0]
            check(
                type(saved["partition"]) is dict
                and type(saved["offset"]) is dict
            )
            lsn = saved["offset"].get("commit_lsn")
            check(
                isinstance(lsn, str)
                and bool(re.fullmatch(r"[0-9a-fA-F:]+", lsn))
            )
        return offsets

    def connect_evidence(self):
        """公式タグで起動したConnectの機能と診断値を区別する。"""
        architecture = observation(
            lambda: self.compose("exec", "-T", CONNECT, "uname", "-m").strip()
        )
        platform = {b"x86_64": "linux/amd64", b"aarch64": "linux/arm64"}.get(
            architecture, "UNAVAILABLE"
        )
        plugin = connect_plugin(self.rest("/connector-plugins"))
        check(plugin is not None, "CDC_CONNECT_SQLSERVER_PLUGIN_UNAVAILABLE")
        release = version_evidence(plugin.get("version"))
        worker = observation(lambda: json.dumps(self.rest("/"))) or ""
        java = (
            observation(
                lambda: self.compose(
                    "exec", "-T", CONNECT, "sh", "-c", "java -version 2>&1"
                ).decode()
            )
            or ""
        )
        ident = observation(lambda: self.started(CONNECT)[0])
        image = (
            observation(
                lambda: (
                    command(
                        (
                            *DOCKER,
                            "inspect",
                            "--type",
                            "container",
                            "--format",
                            "{{.Image}}",
                            ident,
                        )
                    )
                    .decode()
                    .strip()
                )
            )
            if ident
            else None
        )
        digests = (
            observation(
                lambda: json.loads(
                    command(
                        (
                            *DOCKER,
                            "image",
                            "inspect",
                            "--format",
                            "{{json .RepoDigests}}",
                            image,
                        )
                    )
                )
            )
            if isinstance(image, str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            else None
        )
        commit = (
            observation(
                lambda: (
                    command(("git", "-C", str(ROOT), "rev-parse", "HEAD"))
                    .decode()
                    .strip()
                )
            )
            or ""
        )
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        observed = {
            "CONFIGURED_TAG": CONNECT_IMAGE,
            "ARCHITECTURE": platform,
            "SQLSERVER_PLUGIN": release,
            "GIT_SHA": (
                commit
                if re.fullmatch(r"[0-9a-f]{40}", commit)
                else "UNAVAILABLE"
            ),
            "GITHUB_RUN_ID": (
                run_id
                if re.fullmatch(r"[0-9]{1,25}", run_id)
                else "UNAVAILABLE"
            ),
        }
        for label, payload in (
            ("connect-worker", worker),
            ("connect-java", java),
            (
                "connect-image",
                json.dumps({"image_id": image, "repo_digests": digests}),
            ),
        ):
            observed.update(runtime_evidence(label, payload))
        for label, value in observed.items():
            print(f"CDC_INFRA_CONNECT_{label}={value}", flush=True)

    def java(self, service):
        """稼働JVMのexeとJDKを確認し、UID・制限値だけを受入証跡にする。"""
        check(service == BROKER)
        version = self.compose(
            "exec",
            "-T",
            service,
            "sh",
            "-ec",
            "for exe in /proc/[0-9]*/exe; do "
            'candidate=$(readlink "$exe" 2>/dev/null) || continue; '
            'if test "$candidate" = "$JAVA_HOME/bin/java"; then '
            'exec "$JAVA_HOME/bin/java" -XshowSettings:properties '
            "-version 2>&1; fi; "
            "done; exit 1",
        ).decode()
        full = re.findall(r"(?m)^\s*java.runtime.version = (\S+)\s*$", version)
        check(len(full) == 1 and patched_runtime(full[0]))
        uid = self.compose("exec", "-T", service, "id", "-u").decode().strip()
        check(uid in ("1000", "1001"))
        container = self.compose("ps", "-q", service).decode().strip()
        check(re.fullmatch(r"[0-9a-f]{64}", container) is not None)
        raw = (
            command(
                (
                    *DOCKER,
                    "inspect",
                    "--type",
                    "container",
                    "--format",
                    "{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}}",
                    container,
                )
            )
            .decode()
            .split()
        )
        check(raw == [str(2 * 1024**3), str(2 * 10**9)])
        print(
            f"CDC_INFRA_RUNTIME={service} JAVA={full[0]} UID={uid} "
            f"MEMORY={raw[0]} CPU_NANO={raw[1]}",
            flush=True,
        )


def observation(probe):
    """診断失敗で元の不合格を隠さず、例外本文は使用しない。"""
    try:
        return probe()
    except Exception:
        return None


def metadata_receipt(reader):
    """既存限定readerの読取可否を固定文字にする。GRANTは実行しない。"""
    markers = []
    for table in CDC_CATALOGS:
        try:
            execute(reader, f"SELECT TOP (0) * FROM [cdc].[{table}]")
        except pymssql.Error as error:
            markers.append(
                "DENIED" if error.args[:1] == (229,) else "SQL_ERROR"
            )
        else:
            markers.append("READABLE")
    return markers


def snapshot_receipt(runtime, reader):
    """選定表の存在や実効状態を、名前・値・traceなしで記録する。"""
    highs = []
    for table in TABLES:
        topic = f"{PREFIX}.{DATABASE}.{SCHEMA}.{table}"
        high = observation(lambda: runtime.high(topic))
        highs.append(high_receipt(high))
    history = high_receipt(observation(lambda: runtime.high(HISTORY)))
    offsets = observation(runtime.offsets)
    offset_state = (
        high_receipt(len(offsets)) if isinstance(offsets, list) else "UNKNOWN"
    )
    status = observation(
        lambda: runtime.rest(f"/connectors/{CONNECTOR}/status")
    )
    connector, task, cause = worker_receipt(status)
    reader_receipt = observation(lambda: metadata_receipt(reader))
    summary = {
        "selected_tables_in_contract_order": highs,
        "schema_history": history,
        "connect_config_topic": high_receipt(
            observation(lambda: runtime.high(PREFIX + "-connect-config"))
        ),
        "offset": offset_state,
        "connector": connector,
        "task": task,
        "reported_fault": cause,
        "reader_catalog_change_captured_time": reader_receipt
        or ["UNKNOWN"] * 3,
    }
    print("CDC_INFRA_SNAPSHOT_RECEIPT=" + json.dumps(summary), flush=True)


def verify_jdbc_hostname(runtime, stage_dir, port):
    """実Connectと同じJDBC JARで合成SQLの正常名とSAN不一致を確認する。"""
    plugin = "/kafka/connect/debezium-connector-sqlserver"
    found = (
        runtime.compose(
            "exec",
            "-T",
            CONNECT,
            "find",
            plugin,
            "-type",
            "f",
            "-name",
            "mssql-jdbc-*.jar",
        )
        .decode()
        .strip()
    )
    check(
        re.fullmatch(
            re.escape(plugin) + r"/mssql-jdbc-[A-Za-z0-9_.-]+\.jar", found
        )
    )
    jar = stage_dir / "fixture-jdbc.jar"
    runtime.compose("cp", f"{CONNECT}:{found}", str(jar))
    probe = ROOT / "tests/integration/sqlserver/SqlTlsHostnameProbe.java"
    private_input = (
        stage_dir / "cdc-infrastructure-sql.properties"
    ).read_bytes()
    truststore = stage_dir / "cdc-infrastructure-private.p12"
    for hostname, expected in (
        ("localhost", 0),
        ("mismatch.example.invalid", 3),
    ):
        result = captured_run(
            (
                "java",
                "--class-path",
                str(jar),
                str(probe),
                port,
                hostname,
                str(truststore),
                DATABASE,
            ),
            input=private_input,
            capture_output=True,
            check=False,
            timeout=35,
        )
        check(result.returncode == expected)
    stage("SQL_JDBC_CERTIFICATE_NAME_MISMATCH_REJECTED")


def host_uid_failure(stderr):
    """合成UIDプローブが出す固定値だけを採用し、他の出力を捨てる。"""
    fixed = {
        b"UID_PROBE_SCOPE",
        b"UID_PROBE_SOCKET",
        b"UID_PROBE_SOURCE",
        b"UID_PROBE_HOST_ACCESS",
        b"UID_PROBE_PLAN",
        b"UID_PROBE_TOPICS",
        b"UID_PROBE_WRONG_REGISTER_MOUNT",
        b"UID_PROBE_BAD_METADATA",
        b"UID_PROBE_SETUP",
    }
    label = stderr.strip()
    return label.decode("ascii") if label in fixed else "UID_PROBE_LAUNCH"


def verify_host_uid_boundary(runtime):
    """合成UIDだけをsudoで分け、実plan/topicsが秘密を開かないことを確認する。"""
    permitted = {
        "GITHUB_ACTIONS",
        "RUNNER_ENVIRONMENT",
        "RUNNER_OS",
        "GITHUB_REPOSITORY",
        "GITHUB_EVENT_NAME",
        "GITHUB_EVENT_PATH",
        "GITHUB_REF",
        "GITHUB_WORKFLOW_REF",
        *(
            "CDC_INFRA_" + service + "_CI_IMAGE_" + field
            for service in ("KAFKA",)
            for field in ("CONFIG", "MANIFEST")
        ),
    }
    output = command(
        (
            "sudo",
            "-n",
            "env",
            "-i",
            "PATH=/usr/local/sbin:/usr/local/bin:"
            "/usr/sbin:/usr/bin:/sbin:/bin",
            *(
                f"{name}={value}"
                for name, value in runtime.cli_env.items()
                if name in permitted
            ),
            "/usr/bin/python3",
            str(Path(__file__).with_name("cdc_infrastructure_uid_probe.py")),
            str(runtime.private),
        ),
        seconds=360,
        classify=host_uid_failure,
    )
    if output.strip() != b"CDC_INFRA_UID1000_METADATA_PROBE_PASS":
        raise FixtureError("UID_PROBE_RECEIPT")
    stage("SQL_PRIVATE_INPUT_HOST_UID1000_METADATA_ONLY")


def verify_bad_store_before_register(runtime, stage_dir):
    """合成の同一bindだけに不正内容を入れ、登録前の拒否を確認する。"""
    hosted()
    # workflowはUID1001、またはこの使い捨てrunnerのrootだけで実行する。
    check(os.getuid() in {0, 1001})
    truststore = stage_dir / "cdc-infrastructure-private.p12"
    check(truststore.is_absolute() and truststore.resolve() == truststore)
    descriptor = os.open(truststore, os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r+b") as fixture:
        attributes = os.fstat(fixture.fileno())
        check(
            stat.S_ISREG(attributes.st_mode)
            and attributes.st_uid == 1001
            and stat.S_IMODE(attributes.st_mode) == 0o600
            and 0 < attributes.st_size <= 4 * 1024 * 1024
        )
        original = fixture.read()

        def replace_synthetic_bytes(content):
            """bind済みのinode・所有者・権限を変更しない。"""
            fixture.seek(0)
            fixture.write(content)
            fixture.truncate()
            fixture.flush()

        try:
            replace_synthetic_bytes(b"invalid synthetic PKCS12")
            runtime.contract("register", expect="PRIVATE_TRUSTSTORE_INVALID")
        finally:
            replace_synthetic_bytes(original)
    stage("SQL_TLS_BAD_STORE_REJECTED_BEFORE_REGISTER")


def verify_private_surfaces(runtime, stage_dir, archive_dir):
    """合成の所有サービス以外を調べず、結果は全てメモリー内で比較する。"""
    audit = ACTIVE_SECRET_AUDIT
    check(audit is not None)
    check(runtime.rest("/connectors") == [CONNECTOR])
    stored = runtime.rest(f"/connectors/{CONNECTOR}/config")
    check(
        stored["database.user"] == "${file:/run/stage3/sql.properties:user}"
        and stored["database.password"]
        == "${file:/run/stage3/sql.properties:password}"
    )
    runtime.rest(f"/connectors/{CONNECTOR}/status")
    runtime.rest(f"/connectors/{CONNECTOR}/offsets")
    for service, component in ((CONNECT, "connect"), (BROKER, "broker")):
        container, _ = runtime.started(service)
        runtime.compose(
            "logs",
            "--no-color",
            service,
            surface="connect_log_match"
            if service == CONNECT
            else "container_log_match",
            component=component,
        )
        inspect_and_top(container, component)
    # 入口で所有ラベルを確認した、この一時SQLコンテナだけを参照する。
    command(
        (*DOCKER, "logs", runtime.site),
        surface="container_log_match",
        component="sql_fixture",
    )
    inspect_and_top(runtime.site, "sql_fixture")
    # 秘密入力は証跡ではない。生成JSON/YAML等の非秘密証跡だけを検査。
    artifacts = tuple(
        file
        for folder in (stage_dir, archive_dir)
        for file in folder.iterdir()
        if file.suffix in {".json", ".yaml", ".yml", ".log", ".jar"}
    )
    check(artifacts)
    for file in artifacts:
        check(file.is_file() and not file.is_symlink())
        with file.open("rb") as stream:
            data = stream.read(32 * 1024 * 1024 + 1)
        check(len(data) <= 32 * 1024 * 1024)
        audit.inspect("generated_artifact_match", data, "fixture")


def inspect_and_top(container, component):
    """固定フィールドとargvのみ。inspect全体や対象外プロセスは不要。"""
    env = json.loads(
        command(
            (
                *DOCKER,
                "inspect",
                "--type",
                "container",
                "--format",
                "{{json .Config.Env}}",
                container,
            ),
            surface="container_config_environment_match",
            component=component,
        )
    )
    check(
        isinstance(env, list) and env and all(isinstance(v, str) for v in env)
    )
    # MobyはPID列で所有プロセスを絞る。argsだけでは正常時も失敗する。
    processes = command(
        (*DOCKER, "top", container, "-ww", "-eo", "pid,args"),
        surface="process_argument_match",
        component=component,
        classify=lambda _error: "SYNTHETIC_CONTAINER_TOP_FAILED",
    )
    check(process_argv_rows(processes), "SYNTHETIC_CONTAINER_TOP_INVALID")


def verify(stage_dir, port, site, directory, *, poc, scope):
    """公開する合成CIログを先に照合してからランナーへ渡す。"""
    global ACTIVE_SECRET_AUDIT
    fixture_passwords = {
        login: "Aa9!" + token_hex(24) for login in (READER, WRITER)
    }
    trust_password = None if poc else token_hex(24)
    audit = SecretAudit(
        fixture_passwords[READER], fixture_passwords[WRITER], trust_password
    )
    ACTIVE_SECRET_AUDIT = audit
    stdout, stderr = sys.stdout, sys.stderr
    try:
        with (
            redirect_stdout(GuardedText(stdout, audit, "stdout_match")),
            redirect_stderr(GuardedText(stderr, audit, "stderr_match")),
        ):
            stage("SQL2022_CONTRACT")
            fixture = prepare_sql(stage_dir, port, fixture_passwords)
            verify_runtime(
                stage_dir,
                port,
                site,
                directory,
                fixture,
                trust_password,
                poc=poc,
                scope=scope,
            )
            if scope == "smoke":
                audit.completeness(smoke=True)
            else:
                print(
                    "CDC_INFRA_SYNTHETIC_FINGERPRINTS=" + audit.fingerprints(),
                    flush=True,
                )
            stage("FIXTURE_PASS")
    except SyntheticSecretFound:
        raise FixtureError("SYNTHETIC_PRIVATE_GATE_FAILED") from None
    finally:
        ACTIVE_SECRET_AUDIT = None
        print(
            "CDC_INFRA_PRIVATE_EVIDENCE=" + audit.receipt(),
            file=stdout,
            flush=True,
        )


class FunctionalSmokeRuntime(Runtime):
    """既存デモ用経路の実broker状態をConnect作成の前後で検査する。"""

    def require_image(self, service, slot):
        """実行中コンテナのプラットフォームmanifestを受け渡し証跡と照合。"""
        from cdc_infrastructure_images import (
            ImageError,
            require_manifest_descriptor,
        )

        ident, _ = self.started(service)
        raw = command(
            (
                *DOCKER,
                "inspect",
                "--type",
                "container",
                "--format",
                "{{json .ImageManifestDescriptor}}",
                ident,
            )
        )
        try:
            require_manifest_descriptor(
                json.loads(raw),
                self.cli_env[f"CDC_INFRA_{slot}_CI_IMAGE_MANIFEST"],
                platform_required=True,
            )
        except (ImageError, ValueError):
            raise FixtureError("CDC_SMOKE_RUNNING_MANIFEST_MISMATCH") from None

    def observe_topics(self):
        """この試験のbrokerからアプリ用topicの一覧を読み取る。"""
        from cdc_infrastructure import BROKER_NATIVE

        try:
            raw = self.compose(
                "exec",
                "-T",
                BROKER,
                "/opt/kafka/bin/kafka-topics.sh",
                "--bootstrap-server",
                self.namespace.bootstrap,
                "--list",
            )
        except FixtureError as error:
            if str(error) != "COMMAND_FAILED":
                raise
            return None
        try:
            rows = (
                []
                if raw in (b"", b"\n", b"\r\n")
                else raw.decode("utf-8").splitlines()
            )
        except UnicodeError:
            raise FixtureError("CDC_SMOKE_TOPIC_LIST_INVALID") from None
        check(
            all(re.fullmatch(r"[0-9A-Za-z._-]{1,249}", row) for row in rows)
            and len(rows) == len(set(rows)),
            "CDC_SMOKE_TOPIC_LIST_INVALID",
        )
        return set(rows) - BROKER_NATIVE

    def contract(self, action, *, expect=None, seconds=150):
        """実brokerを観測し、従来の本体CLIから事前作成・照合を行う。"""
        from cdc_infrastructure import topic_contract

        run = super().contract
        if action != "topics" or expect is not None:
            return run(action, expect=expect, seconds=seconds)

        def require_no_connect():
            check(
                not self.compose("ps", "--all", "--quiet", CONNECT).strip(),
                "CDC_SMOKE_WORKER_CREATED_BEFORE_TOPICS_READY",
            )

        require_no_connect()
        self.require_image(BROKER, "KAFKA")
        before = poll(
            self.observe_topics, lambda topics: topics is not None, seconds=60
        )
        check(before == set(), "CDC_SMOKE_BROKER_ALREADY_HAS_TOPICS")
        outcome = run(action, expect=expect, seconds=seconds)
        check(
            self.observe_topics()
            == set(
                topic_contract(
                    load_table_config(self.table_file), self.namespace
                )
            ),
            "CDC_SMOKE_TOPIC_PRECREATION_MISMATCH",
        )
        require_no_connect()
        stage("FUNCTIONAL_CDC_SELECTED_TOPICS_BEFORE_CONNECT")
        return outcome


def prove_poc_stream(runtime, writer):
    """合成SQLの変更と確定LSN・履歴・継続証跡を実brokerで検査する。"""
    runtime.connect_evidence()
    status = runtime.rest(
        f"/connectors/{runtime.namespace.connector_name}/status"
    )
    check(
        status["connector"]["state"] == "RUNNING"
        and len(status["tasks"]) == 1
        and status["tasks"][0]["state"] == "RUNNING",
        "CDC_SMOKE_CONNECT_TASK_NOT_RUNNING",
    )
    expected = [(FIXTURE_IDS[0], "r", None, "cdc-infrastructure snapshot")]
    assert_events(runtime, expected)
    initial_offset = persisted(runtime, None)
    history = runtime.state_evidence()
    initial_history = runtime.high(HISTORY)
    key = FIXTURE_IDS[1]
    created = "cdc-infrastructure smoke insert"
    updated = "cdc-infrastructure smoke update"

    write_primary(writer, "insert", key, created)
    expected.append((key, "c", None, created))
    assert_events(runtime, expected)
    write_primary(writer, "update", key, updated)
    expected.append((key, "u", created, updated))
    assert_events(runtime, expected)
    write_primary(writer, "delete", key)
    expected.extend(((key, "d", updated, None), (key, "t", None, None)))
    lsn = assert_events(runtime, expected)
    check(lsn is not None, "CDC_SMOKE_CHANGE_LSN_MISSING")
    offset = persisted(runtime, initial_offset, commit=lsn)
    check(
        runtime.high(HISTORY) == initial_history
        and runtime.state_evidence() == history,
        "CDC_SMOKE_SCHEMA_HISTORY_OR_TOPIC_CHANGED",
    )
    runtime.contract("capture-state")
    runtime.contract("check")
    stage("FUNCTIONAL_CDC_SQL_IUD_AND_DURABLE_STATE_VERIFIED")
    broker_before = runtime.started(BROKER)
    runtime.check_connect_logs("before_connect_restart")
    runtime.compose("restart", CONNECT)
    runtime.contract("check")
    runtime.check_connect_logs("after_connect_restart")
    check(runtime.started(BROKER) == broker_before)
    check(runtime.offsets() == offset, "CDC_SMOKE_OFFSET_RESTORE")
    check(
        runtime.high(HISTORY) == initial_history
        and runtime.state_evidence() == history,
        "CDC_SMOKE_RESTART_HISTORY_CHANGED",
    )
    label = "cdc-infrastructure smoke resume"
    resumed_key = FIXTURE_IDS[2]
    write_primary(writer, "insert", resumed_key, label)
    expected.append((resumed_key, "c", None, label))
    resumed_lsn = assert_events(runtime, expected)
    check(resumed_lsn is not None, "CDC_SMOKE_RESTART_LSN_MISSING")
    persisted(runtime, offset, commit=resumed_lsn)
    stage("FUNCTIONAL_CDC_SAVE_RESUMED_STATE")
    runtime.state = runtime.state.with_name(
        "cdc-infrastructure-smoke-resumed-state-receipt.json"
    )
    runtime.contract("capture-state")
    runtime.contract("check")
    stage("FUNCTIONAL_CDC_CONNECT_RESTART_VERIFIED")


def verify_runtime(
    stage_dir, port, site, directory, fixture, trust_password, *, poc, scope
):
    """共通の起動・片付けの間で、指定範囲の実SQL受入を行う。"""
    admin, reader, writer, sibling, capture_jobs = fixture
    stage("ARCHIVE_EXPECTED_EVIDENCE")
    found = archives(directory)
    verify_images(found)
    stage("PRIVATE_RUNTIME_CONFIG")
    private = create_env(stage_dir, reader, found, trust_password, poc=poc)
    runtime_type = FunctionalSmokeRuntime if scope == "smoke" else Runtime
    runtime = runtime_type(private, site, found, poc=poc)
    write_fixture_selection(runtime.table_file, TABLES)
    plan = json.loads(runtime.contract("plan"))
    check(plan["sql_tls_mode"] == ("poc" if poc else "verified"))
    stage("CLEAN_DEDICATED_COMPOSE")
    check(not runtime.compose("ps", "--all", "-q").strip())
    # 名称移行後も使う永続リソースは旧プロジェクトから流用しない。
    # 使い捨てCIで専用daemonが空であることを起動・削除前に確認する。
    for project in (PROJECT, PREFIX):
        check(
            not command(
                (
                    *DOCKER,
                    "ps",
                    "-aq",
                    "--filter",
                    "label=com.docker.compose.project=" + project,
                )
            ).strip()
        )
    for noun in ("volume", "network"):
        old = command(
            (
                *DOCKER,
                noun,
                "ls",
                "--filter",
                "name=^" + PREFIX + "_",
                "-q",
            )
        )
        check(not old.strip())
    phase = "RUNTIME_START"
    failed = False
    try:
        stage(phase)
        runtime.up(
            pristine=True,
            smoke_topics=scope == "smoke",
            before_register=(
                None
                if poc
                else lambda: verify_bad_store_before_register(
                    runtime, stage_dir
                )
            ),
        )
        if scope == "smoke":
            phase = "POC_SMOKE_KAFKA_CHANGES_AND_STATE"
            stage(phase)
            prove_poc_stream(runtime, writer)
            stage("POC_SMOKE_PASS")
            return
        stage("REGISTERED_CONNECT_READY_BEFORE_HOST_UID_PROBE")
        phase = "HOST_UID_METADATA_PROBE"
        stage(phase)
        verify_host_uid_boundary(runtime)
        runtime.java(BROKER)
        runtime.connect_evidence()
        if not poc:
            verify_jdbc_hostname(runtime, stage_dir, port)
        broker_version = (
            runtime.compose(
                "exec",
                "-T",
                BROKER,
                "/opt/kafka/bin/kafka-topics.sh",
                "--version",
            )
            .decode()
            .strip()
        )
        check(
            re.fullmatch(r"4\.3\.2(?: \(Commit:[a-f0-9]+\))?", broker_version)
        )
        phase = "REGISTRATION_IDEMPOTENT"
        stage(phase)
        runtime.contract("register")
        ACTIVE_SECRET_AUDIT.phase = "registered"
        verify_private_surfaces(runtime, stage_dir, directory)
        # FreeTDSの初期化接続ではなく、CDC読取アカウントのJDBC接続を選ぶ。
        query = (
            "SELECT c.encrypt_option FROM sys.dm_exec_connections AS c "
            "JOIN sys.dm_exec_sessions AS s ON c.session_id = s.session_id "
            "WHERE s.login_name = %s AND s.client_interface_name LIKE %s"
        )
        poll(
            lambda: execute(
                admin,
                query,
                (reader["SOURCE_SQLSERVER_USER"], "%JDBC%"),
            ),
            lambda rows: bool(rows) and all(row[0] == "TRUE" for row in rows),
            seconds=30,
        )
        stage("SQL_JDBC_WIRE_ENCRYPTED")

        phase = "SNAPSHOT"
        stage(phase)
        runtime.prove_all_snapshots()
        expected = [(FIXTURE_IDS[0], "r", None, "cdc-infrastructure snapshot")]
        assert_events(runtime, expected)
        initial_offset = persisted(runtime, None)
        initial_history = runtime.high(HISTORY)
        check(initial_history > 0)

        phase = "STREAM_INSERT_UPDATE_DELETE"
        stage(phase)
        key = FIXTURE_IDS[1]
        phase = "STREAM_INSERT_SQL"
        stage(phase)
        write_primary(writer, "insert", key, "cdc-infrastructure insert")
        phase = "STREAM_INSERT_KAFKA"
        stage(phase)
        expected.append((key, "c", None, "cdc-infrastructure insert"))
        assert_events(runtime, expected)
        phase = "STREAM_UPDATE_SQL"
        stage(phase)
        write_primary(writer, "update", key, "cdc-infrastructure update")
        phase = "STREAM_UPDATE_KAFKA"
        stage(phase)
        expected.append(
            (
                key,
                "u",
                "cdc-infrastructure insert",
                "cdc-infrastructure update",
            )
        )
        assert_events(runtime, expected)
        phase = "STREAM_DELETE_SQL"
        stage(phase)
        write_primary(writer, "delete", key)
        phase = "STREAM_DELETE_AND_TOMBSTONE_KAFKA"
        stage(phase)
        expected.extend(
            (
                (key, "d", "cdc-infrastructure update", None),
                (key, "t", None, None),
            )
        )
        commit = assert_events(runtime, expected)
        phase = "STREAM_COMMITTED_SQL_LSN"
        stage(phase)
        offset = persisted(runtime, initial_offset, commit=commit)
        phase = "STREAM_SCHEMA_HISTORY_AND_TOPIC_STATE"
        stage(phase)
        check(
            runtime.high(HISTORY) >= initial_history,
            "CDC_SCHEMA_HISTORY_REGRESSED",
        )
        history = runtime.state_evidence()
        phase = "STREAM_SAVE_CONTINUITY"
        stage(phase)
        runtime.contract("capture-state")
        runtime.contract("check")

        for target in (CONNECT, BROKER):
            phase = (
                "CONNECT_RESTART_CONTINUITY"
                if target == CONNECT
                else "BROKER_RESTART_CONTINUITY"
            )
            stage(phase)
            other = BROKER if target == CONNECT else CONNECT
            neighbor = runtime.started(other)
            if target == CONNECT:
                runtime.check_connect_logs("before_connect_restart")
            runtime.compose("restart", target)
            runtime.contract("check")
            if target == CONNECT:
                runtime.check_connect_logs("after_connect_restart")
            check(runtime.started(other) == neighbor)
            check(
                runtime.offsets() == offset
                and runtime.state_evidence() == history
            )
        phase = "RESTART_RESUMED_INSERT_SQL"
        stage(phase)
        key = FIXTURE_IDS[2]
        write_primary(writer, "insert", key, "cdc-infrastructure resume")
        expected.append((key, "c", None, "cdc-infrastructure resume"))
        phase = "RESTART_RESUMED_INSERT_KAFKA"
        stage(phase)
        commit = assert_events(runtime, expected)
        phase = "RESTART_RESUMED_DURABLE_LSN"
        stage(phase)
        offset = persisted(runtime, offset, commit=commit)
        phase = "RESTART_SAVE_CONTINUITY"
        stage(phase)
        check(runtime.state_evidence() == history)
        runtime.state = runtime.private.with_name(
            "cdc-infrastructure-cold-state-receipt.json"
        )
        runtime.contract("capture-state")

        phase = "COLD_KAFKA_ARCHIVE_RESTORE_EXISTING_STATE"
        stage(phase)
        runtime.check_connect_logs("before_cold_down")
        runtime.down()
        restore_images(directory, found)
        runtime.select_offline(directory, found)
        phase = "REJECT_FAILED_START_AND_RESTORE"
        stage(phase)
        runtime.exercise_failed_start()
        key = FIXTURE_IDS[3]
        write_primary(writer, "insert", key, "cdc-infrastructure cold")
        runtime.up(pristine=False)
        runtime.java(BROKER)
        runtime.connect_evidence()
        check(runtime.state_evidence() == history)
        expected.append((key, "c", None, "cdc-infrastructure cold"))
        commit = assert_events(runtime, expected)
        persisted(runtime, offset, commit=commit)
        check(sibling_state(admin) == sibling and jobs(admin) == capture_jobs)
        runtime.contract("check")
        ACTIVE_SECRET_AUDIT.phase = "restored"
        verify_private_surfaces(runtime, stage_dir, directory)
        stage("COLD_RESTORED_PRIVATE_SURFACES_VERIFIED")
    except Exception:
        failed = True
        print(f"CDC_INFRA_FAILED_PHASE={phase}", file=sys.stderr)
        if phase == "SNAPSHOT":
            observation(lambda: snapshot_receipt(runtime, reader))
        raise
    finally:
        try:
            try:
                runtime.check_connect_logs("before_final_down")
            finally:
                runtime.down(volumes=True)
        except Exception:
            print("CDC_INFRA_CLEANUP_FAILED", file=sys.stderr)
            if not failed:
                raise


def main():
    """静的診断だけを出力し、scriptの引数は自動生成された合成場所に限る。"""
    hosted()
    check(len(sys.argv) == 6)
    stage_path, port, site, tls, scope = sys.argv[1:]
    check(
        (scope, tls)
        in {("smoke", "poc"), ("full", "verified"), ("full", "poc")}
    )
    directory = Path(stage_path)
    check(
        directory.is_dir()
        and port.isdecimal()
        and 0 < int(port) <= 65535
        and bool(re.fullmatch(r"foundation-r-sqlserver-[0-9a-f]{16}", site))
    )
    stage("SQL_OWNED_HOSTED_CONTAINER")
    require_sql_fixture(site, port)
    verify(
        directory,
        port,
        site,
        Path(os.environ["CDC_INFRA_ARCHIVES_DIR"]),
        poc=tls == "poc",
        scope=scope,
    )


if __name__ == "__main__":
    try:
        main()
    except FixtureError as error:
        print(f"CDC_INFRA_FIXTURE_ERROR={error}", file=sys.stderr)
        raise SystemExit(1) from None
    except Exception as error:
        print(
            f"CDC_INFRA_FIXTURE_ERROR={safe_failure(error)}", file=sys.stderr
        )
        raise SystemExit(1) from None
