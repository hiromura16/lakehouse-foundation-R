"""Hostedの合成SQLだけで明示的なCDC捕捉表追加を実動検査する。"""

import json
import os
import re
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from secrets import token_hex

import cdc_infrastructure_acceptance as base
import cdc_infrastructure_rest_probe as rest_probe
from cdc_infrastructure import capture_headers
from cdc_namespace_config import LEGACY_NAMESPACE, parse_namespace_config

NAMESPACE_FIXTURE = Path(__file__).with_name("cdc_namespace_fixture.json")

TABLES = base.TABLES
FIRST, SECOND = TABLES
DISCOVER = "--discover-isolated-db-schema"
CLI = "--guarded-selection-cli"


def data_topic(runtime, table):
    """事前に決めた二つの合成表でだけKafkaデータを読む。"""
    base.check(table in TABLES)
    return runtime.namespace.data_topic(base.DATABASE, base.SCHEMA, table)


def write_selection(directory, name, tables):
    """新規の私有ファイルに、合成表だけの正準選定を書く。"""
    base.check(
        name in {"initial", "expanded"} and tuple(tables) in {(FIRST,), TABLES}
    )
    path = directory / f"cdc-table-selection-{name}.json"
    base.write_fixture_selection(path, tables)
    return path


def guarded_cli():
    """Hostedの選択試験に限定して、合成ConnectorのPUTも観測する。"""
    del sys.argv[1]
    return rest_probe.main(allow_put=True)


def select_operator_table(root, table_config):
    """設定ルートを保ったまま、正本で表一覧の参照先だけを変える。"""
    entry = root / "config.json"
    operator = {
        "version": 1,
        "runtime": {"env_file": "sources/cdc-infrastructure.env"},
        "source": {"table_config": str(table_config.relative_to(root))},
        "kafka": {"namespace_config": "profiles/site-kafka.json"},
    }
    if entry.exists() and json.loads(entry.read_bytes()) == operator:
        return
    entry.write_text(json.dumps(operator), encoding="utf-8")
    entry.chmod(0o600)


def contract(
    runtime,
    config,
    action,
    *options,
    timeout=150,
    expected_error=None,
):
    """実CLIを実行し、観測件数と固定診断だけを外に出す。"""
    audit = base.ACTIVE_SECRET_AUDIT
    reader, writer, *trust = [
        marker.decode("ascii") for marker in audit.markers
    ]
    namespace = runtime.namespace
    if runtime.config_root is None:
        settings = (
            "--env-file",
            str(runtime.private),
            "--table-config",
            str(config),
        )
        container = None
    else:
        select_operator_table(runtime.config_root, config)
        settings = ("--config-root", str(runtime.config_root))
        container = None
        if action != "plan" and expected_error is None:
            # topics は初回には Broker だけで足りる。表追加時は稼働中の
            # Connector を読むため、同じ project の実コンテナを観測する。
            running = (
                runtime.compose("ps", "-q", base.CONNECT).decode().strip()
            )
            base.check(not running or re.fullmatch(r"[a-f0-9]{64}", running))
            container = running or None
    result = base.captured_run(
        (
            sys.executable,
            str(Path(__file__).resolve()),
            CLI,
            *settings,
            *options,
            action,
        ),
        cwd=base.ROOT,
        check=False,
        capture_output=True,
        timeout=timeout,
        env=runtime.cli_env,
        input=json.dumps(
            {
                "reader": reader,
                "writer": writer,
                "trust": trust[0] if trust else None,
                "connector": namespace.connector_name,
                "listener": namespace.connect_listener,
                "connect_container": container,
            }
        ).encode("ascii"),
    )
    lines = result.stderr.decode("utf-8", errors="replace").splitlines()
    base.check(lines and lines[-1].startswith(rest_probe.PREFIX))
    receipt = json.loads(lines.pop().removeprefix(rest_probe.PREFIX))
    audit.merge_contract_receipt(receipt, rest_probe.FIELDS)
    if expected_error is not None:
        base.check(
            result.returncode != 0
            and not result.stdout
            and "\n".join(lines).strip() == expected_error
            and not any(
                count
                for verb in receipt["methods"].values()
                for count in verb.values()
            ),
            "CDC_NAMESPACE_WRONG_RECEIPT_NOT_REJECTED",
        )
        return None
    if result.returncode:
        diagnostic = re.fullmatch(
            r"(?:ERROR: )?([A-Z][A-Z_]{2,65})", "\n".join(lines).strip()
        )
        if diagnostic:
            print(
                f"CDC_SELECTION_CONTRACT_ERROR={diagnostic[1]}"
                f" ACTION={action}",
                flush=True,
            )
        raise base.FixtureError("CDC_SELECTION_CONTRACT_FAILED")
    return json.loads(result.stdout)


def broker(runtime, program, *args):
    """用途を限定した合成broker CLIを固定経路で実行する。"""
    base.check(program in {"topics", "console-consumer"})
    return runtime.compose(
        "exec",
        "-T",
        base.BROKER,
        f"/opt/kafka/bin/kafka-{program}.sh",
        "--bootstrap-server",
        runtime.namespace.bootstrap,
        *args,
    )


def topic_names(runtime):
    """値を購読せず、この使い捨てbrokerのtopic名だけを照合する。"""
    raw = broker(runtime, "topics", "--list")
    rows = raw.decode("utf-8").splitlines()
    base.check(len(rows) == len(set(rows)), "CDC_SELECTION_TOPIC_LIST_INVALID")
    return set(rows)


def topic_id(runtime, topic):
    """同名で作り直されていないことをKafkaのIDで確認する。"""
    base.check(
        topic
        in {
            *(data_topic(runtime, table) for table in TABLES),
            runtime.namespace.history_topic,
            runtime.namespace.offset_topic,
        }
    )
    raw = broker(runtime, "topics", "--topic", topic, "--describe").decode()
    ids = re.findall(
        r"\bTopic:\s+"
        + re.escape(topic)
        + r"\s+TopicId:\s+"
        + r"([A-Za-z0-9_-]{22})(?:\s|$)",
        raw,
    )
    base.check(len(ids) == 1, "CDC_SELECTION_TOPIC_ID_INVALID")
    return ids[0]


def history_prefix(runtime, count):
    """既存schema historyの固定範囲を、値を出力せずに証明する。"""
    base.check(0 < count <= base.LIMIT, "CDC_SELECTION_HISTORY_COUNT")
    raw = broker(
        runtime,
        "console-consumer",
        *base.read_arguments(runtime.namespace.history_topic, 0, count),
    )
    try:
        return base.framed_digest(raw, first=0, count=count, kind="history")
    except base.RecordProofError:
        raise base.FixtureError("CDC_SELECTION_HISTORY_INVALID") from None


def lsn_rank(lsn):
    """SQL ServerのLSN形式と非ゼロ値を確認し、比較用の値にだけ変換する。"""
    base.check(
        type(lsn) is str
        and re.fullmatch(r"[a-fA-F0-9]{8}:[a-fA-F0-9]{8}:[a-fA-F0-9]{4}", lsn),
        "CDC_SELECTION_LSN_INVALID",
    )
    number = int(lsn.replace(":", ""), 16)
    base.check(number > 0, "CDC_SELECTION_LSN_INVALID")
    return number


def durable(runtime, commit):
    """実イベントまでコミット済みの同じ単一offset partitionを確認する。"""
    floor = lsn_rank(commit)
    partition = {
        "server": runtime.namespace.data_prefix,
        "database": base.DATABASE,
    }

    def acceptable(rows):
        """未確定のsnapshot状態を進捗として扱わない。"""
        if not rows:
            return False
        base.check(
            len(rows) == 1 and rows[0]["partition"] == partition,
            "CDC_SELECTION_OFFSET_PARTITION",
        )
        offset = rows[0]["offset"]
        return (
            not offset.get("snapshot")
            and lsn_rank(offset["commit_lsn"]) >= floor
        )

    row = base.poll(runtime.offsets, acceptable, seconds=120)[0]
    return row["partition"], lsn_rank(row["offset"]["commit_lsn"])


def insert_second(writer, key):
    """合成writer契約どおりに追加した二番目の表へ一行だけ投入する。"""
    base.check(key in base.FIXTURE_IDS)
    return base.execute(
        writer,
        f"INSERT [{base.SCHEMA}].[{SECOND}] "
        f"([{base.PK}],[{base.LABEL}]) VALUES (%s,%s)",
        (key, "個別に選んだ合成表"),
    )


def second_change(runtime, key):
    """選定追加前の行が再スナップショットされず、追加後のcが届く。"""
    topic = data_topic(runtime, SECOND)
    count = base.poll(
        lambda: runtime.high(topic), lambda high: high >= 1, seconds=90
    )
    base.check(count == 1, "CDC_SELECTION_SECOND_EVENT_COUNT")
    raw = runtime.read_data(topic, count)
    raw_key, separator, raw_value = raw.strip().partition(b"\t")
    pk = base.PK
    base.check(separator == b"\t", "CDC_SELECTION_SECOND_ENVELOPE")
    identity = base.typed_payload(json.loads(raw_key))
    record = base.typed_payload(json.loads(raw_value))
    source = record["source"]
    base.check(
        identity == {pk: key}
        and record["op"] == "c"
        and record["before"] is None
        and record["after"][pk] == key
        and (source["db"], source["schema"], source["table"])
        == (base.DATABASE, base.SCHEMA, SECOND),
        "CDC_SELECTION_SECOND_EVENT_CONTRACT",
    )
    return lsn_rank(source["commit_lsn"])


def isolated(runtime):
    """既存projectの資源が少しでもあれば起動や削除をしない。"""
    base.check(not runtime.compose("ps", "--all", "-q").strip())
    for project in {base.PROJECT, runtime.namespace.compose_project}:
        base.check(
            not base.command(
                (
                    *base.DOCKER,
                    "ps",
                    "-aq",
                    "--filter",
                    "label=com.docker.compose.project=" + project,
                )
            ).strip()
        )
    for kind in ("volume", "network"):
        base.check(
            not base.command(
                (
                    *base.DOCKER,
                    kind,
                    "ls",
                    "--filter",
                    "name=^" + runtime.namespace.resource_prefix + "_",
                    "-q",
                )
            ).strip()
        )


def first_flow(runtime, writer):
    """一表だけでr/c/u/dとtombstoneが正しく連続する。"""
    one = base.FIXTURE_IDS[1]
    expected = [
        (base.FIXTURE_IDS[0], "r", None, "cdc-infrastructure snapshot")
    ]
    base.assert_events(runtime, expected)
    base.write_primary(writer, "insert", one, "selection before insert")
    expected.append((one, "c", None, "selection before insert"))
    base.assert_events(runtime, expected)
    base.write_primary(writer, "update", one, "selection before update")
    expected.append(
        (one, "u", "selection before insert", "selection before update")
    )
    base.assert_events(runtime, expected)
    base.write_primary(writer, "delete", one)
    expected += [
        (one, "d", "selection before update", None),
        (one, "t", None, None),
    ]
    return expected, durable(runtime, base.assert_events(runtime, expected))


def verify_selection(directory, port, site, *, poc, audit, managed=False):
    """正準な合成CDCの一表→二表と継続性を新規隔離環境だけで検査する。"""
    root = directory / "explicit-site-config" if managed else directory
    table_dir = root
    settings_dir = directory
    secret_directory = None
    namespace = LEGACY_NAMESPACE
    if managed:
        settings_dir = root / "sources"
        secret_directory = root / "secrets" / "sqlserver-fixture"
        table_dir = root / "catalog"
        namespace_file = root / "profiles/site-kafka.json"
        for child in (
            settings_dir,
            secret_directory,
            table_dir,
            namespace_file.parent,
        ):
            child.mkdir(mode=0o700, parents=True)
        namespace_file.write_bytes(NAMESPACE_FIXTURE.read_bytes())
        namespace_file.chmod(0o600)
        namespace = parse_namespace_config(namespace_file.read_bytes())
        os.environ["XDG_DATA_HOME"] = str(directory / "separate-receipts")
    first_cfg = write_selection(table_dir, "initial", (FIRST,))
    expanded_cfg = write_selection(table_dir, "expanded", TABLES)
    passwords = {
        base.READER: audit.markers[0].decode("ascii"),
        base.WRITER: audit.markers[1].decode("ascii"),
    }
    admin, reader, writer, sibling, jobs = base.prepare_sql(
        directory, port, passwords
    )
    found = base.archives(Path(os.environ["CDC_INFRA_ARCHIVES_DIR"]))
    base.verify_images(found)
    trust = audit.markers[2].decode("ascii") if not poc else None
    settings = base.create_env(
        directory,
        reader,
        found,
        trust,
        poc=poc,
        secret_directory=secret_directory,
    )
    if managed:
        settings = settings.rename(settings_dir / settings.name)
    runtime = base.Runtime(settings, site, found, poc=poc, namespace=namespace)
    if managed:
        runtime.config_root = root
        runtime.state = (
            Path(os.environ["XDG_DATA_HOME"])
            / "foundation-r/cdc/receipts/continuity.json"
        )
        runtime.state.parent.mkdir(mode=0o700, parents=True)
        plan = contract(runtime, first_cfg, "plan")
        names = plan["compose_non_secret_variables"]
        base.check(
            plan["compose_project"] == namespace.compose_project
            and plan["connector_name"] == namespace.connector_name
            and plan["kafka_bootstrap"] == namespace.bootstrap
            and set(plan["infrastructure_topics"])
            == set(namespace.infrastructure_topics)
            and plan["table_config_path"] == str(first_cfg)
            and not plan["compose_start_performed"],
            "CDC_NAMESPACE_PLAN_MISMATCH",
        )
        compose_names = root / "compose-names.env"
        compose_names.write_text(
            "".join(f"{key}={value}\n" for key, value in names.items()),
            encoding="ascii",
        )
        compose_names.chmod(0o600)
        runtime.stack += ("--env-file", str(compose_names))
        base.stage("NAMESPACE_CONFIG_PLAN_VERIFIED")
    isolated(runtime)
    last = "PLAN"
    failed = False
    try:
        first = data_topic(runtime, FIRST)
        second = data_topic(runtime, SECOND)
        plan = contract(runtime, first_cfg, "plan")
        base.check(set(plan["expected_data_topics"]) == {first})
        last = "INITIALIZE"
        base.stage("TABLE_SELECTION_ONE")
        runtime.compose("up", "-d", "--pull", "never", base.BROKER)

        def precreate_on_empty_broker():
            """実Kafkaの空一覧からConnect未作成の状態でtopicを揃える。"""
            base.check(
                not runtime.compose(
                    "ps", "--all", "--quiet", base.CONNECT
                ).strip(),
                "CDC_SELECTION_CONNECT_EXISTS_BEFORE_TOPIC_INIT",
            )

            def observe_initial():
                """Kafkaが待受を始めた後の未加工のstdoutを得る。"""
                try:
                    return broker(runtime, "topics", "--list")
                except base.FixtureError as error:
                    if str(error) != "COMMAND_FAILED":
                        raise
                    return None

            raw = base.poll(
                observe_initial, lambda output: output is not None, seconds=60
            )
            base.check(raw == b"\n", "CDC_SELECTION_EXPECTED_LONE_LF")
            contract(runtime, first_cfg, "topics", "--initialize")
            required = {*runtime.namespace.infrastructure_topics, first}
            base.check(
                len(runtime.namespace.infrastructure_topics) == 4
                and len(required) == 5
                and required == topic_names(runtime)
                and not runtime.compose(
                    "ps", "--all", "--quiet", base.CONNECT
                ).strip(),
                "CDC_SELECTION_TOPICS_NOT_READY_BEFORE_CONNECT",
            )
            base.stage("CDC_SELECTION_EMPTY_BROKER_PRECREATION_VERIFIED")

        base.prepare_and_start_worker(
            runtime.compose,
            precreate_on_empty_broker,
            runtime.attach,
            base.CONNECT,
        )
        contract(runtime, first_cfg, "register", "--initialize", DISCOVER)
        audit.phase = "registered"
        base.stage("CDC_SELECTION_CONNECT_STARTED_AFTER_TOPICS")
        status = runtime.rest(
            f"/connectors/{runtime.namespace.connector_name}/status"
        )
        base.check(
            status["connector"]["state"] == "RUNNING"
            and len(status["tasks"]) == 1
            and status["tasks"][0]["state"] == "RUNNING",
            "CDC_SELECTION_CONNECT_TASK_NOT_RUNNING",
        )
        expected, before_offset = first_flow(runtime, writer)
        existing = topic_names(runtime)
        base.check(
            {
                name
                for name in existing
                if name.startswith(runtime.namespace.data_prefix + ".")
            }
            == {first},
            "CDC_SELECTION_ONE_TABLE_ONLY",
        )
        identities = tuple(
            topic_id(runtime, topic)
            for topic in (
                first,
                runtime.namespace.history_topic,
                runtime.namespace.offset_topic,
            )
        )
        runtime_ids = tuple(
            runtime.started(service) for service in (base.BROKER, base.CONNECT)
        )
        history_high = runtime.high(runtime.namespace.history_topic)
        base.check(history_high > 0, "CDC_SELECTION_SCHEMA_HISTORY_EMPTY")
        old_history = history_prefix(runtime, history_high)
        base.stage("CDC_SELECTION_SQL_IUD_LSN_OFFSET_HISTORY_VERIFIED")
        old_config = runtime.rest(
            f"/connectors/{runtime.namespace.connector_name}/config"
        )
        last = "EXPAND"
        base.stage("TABLE_SELECTION_EXPLICIT_UPDATE")
        plan = contract(runtime, expanded_cfg, "plan", DISCOVER)
        base.check(set(plan["expected_data_topics"]) == {first, second})
        proposed = contract(runtime, expanded_cfg, "diff", DISCOVER)
        selection = proposed["connector_diff"]
        base.check(
            selection["table_selection"] == "different"
            and selection["added_table_count"] == 1
            and selection["removed_table_count"] == 0
            and not selection["other_connector_settings_differ"],
            "CDC_SELECTION_DIFF_INVALID",
        )
        contract(runtime, expanded_cfg, "topics", "--initialize")
        base.check(
            topic_names(runtime) - existing == {second}
            and existing <= topic_names(runtime)
            and runtime.high(second) == 0,
            "CDC_SELECTION_UNEXPECTED_TOPIC_MUTATION",
        )
        puts_before = audit.rest_methods["PUT"].copy()
        contract(
            runtime, expanded_cfg, "register", "--update-existing", DISCOVER
        )
        base.check(
            all(
                audit.rest_methods["PUT"][kind] == puts_before[kind] + 1
                for kind in ("request", "response")
            ),
            "CDC_SELECTION_EXPECTED_EXACTLY_ONE_PUT",
        )
        committed = runtime.offsets()
        base.check(
            len(committed) == 1
            and committed[0]["partition"] == before_offset[0]
            and not committed[0]["offset"].get("snapshot")
            and lsn_rank(committed[0]["offset"]["commit_lsn"])
            >= before_offset[1],
            "CDC_SELECTION_OFFSET_LOST_DURING_UPDATE",
        )
        running = runtime.rest(
            f"/connectors/{runtime.namespace.connector_name}/config"
        )
        selection_field = "table.include.list"
        before_headers = capture_headers(
            base.load_table_config(first_cfg), runtime.namespace
        )
        after_headers = capture_headers(
            base.load_table_config(expanded_cfg), runtime.namespace
        )
        base.check(
            set(running[selection_field].split(","))
            == {rf"{base.SCHEMA}\.{table}" for table in TABLES}
            and all(
                old_config.get(key) == value
                for key, value in before_headers.items()
            )
            and all(
                running.get(key) == value
                for key, value in after_headers.items()
            )
            and {
                key: value
                for key, value in running.items()
                if key != selection_field and key not in after_headers
            }
            == {
                key: value
                for key, value in old_config.items()
                if key != selection_field and key not in before_headers
            },
            "CDC_SELECTION_CONNECTOR_DRIFT",
        )
        last = "CONTINUITY"
        base.stage("TABLE_SELECTION_POST_UPDATE")
        key = base.FIXTURE_IDS[2]
        insert_second(writer, key)
        second_lsn = second_change(runtime, key)
        base.write_primary(writer, "insert", key, "selection after update")
        expected.append((key, "c", None, "selection after update"))
        after_commit = base.assert_events(runtime, expected)
        after_offset = durable(runtime, after_commit)
        base.check(
            after_offset[0] == before_offset[0]
            and before_offset[1] < second_lsn <= after_offset[1]
            and after_offset[1] > before_offset[1],
            "CDC_SELECTION_OFFSET_HISTORY_DRIFT",
        )
        base.check(
            identities
            == tuple(
                topic_id(runtime, topic)
                for topic in (
                    first,
                    runtime.namespace.history_topic,
                    runtime.namespace.offset_topic,
                )
            )
            and runtime.high(runtime.namespace.history_topic) >= history_high
            and history_prefix(runtime, history_high) == old_history
            and tuple(
                runtime.started(service)
                for service in (base.BROKER, base.CONNECT)
            )
            == runtime_ids,
            "CDC_SELECTION_TOPIC_OR_RUNTIME_DRIFT",
        )
        base.check(
            topic_names(runtime) == existing | {second}
            and runtime.rest("/connectors")
            == [runtime.namespace.connector_name]
            and base.sibling_state(admin) == sibling
            and base.jobs(admin) == jobs,
            "CDC_SELECTION_SIBLING_MUTATION",
        )
        contract(
            runtime,
            expanded_cfg,
            "capture-state",
            DISCOVER,
            "--state-receipt",
            str(runtime.state),
        )
        contract(
            runtime,
            expanded_cfg,
            "check",
            DISCOVER,
            "--state-receipt",
            str(runtime.state),
        )
        base.check(
            not any(audit.matches.values()),
            "CDC_SELECTION_PRIVATE_GATE_FAILED",
        )
        if managed:
            receipt = json.loads(runtime.state.read_bytes())
            base.check(
                receipt["version"] == 2
                and receipt["effective_namespace_sha256"]
                == namespace.effective_sha256,
                "CDC_NAMESPACE_RECEIPT_IDENTITY",
            )
            altered = json.loads(namespace_file.read_bytes())
            altered["connect_group"] += "-other"
            namespace_file.write_text(json.dumps(altered), encoding="utf-8")
            contract(
                runtime,
                expanded_cfg,
                "check",
                DISCOVER,
                "--state-receipt",
                str(runtime.state),
                expected_error="CONTINUITY_RECEIPT_INVALID",
            )
            base.stage("NAMESPACE_FOREIGN_RECEIPT_REJECTED")
        base.stage("TABLE_SELECTION_PASS")
    except Exception:
        failed = True
        print(
            "CDC_SELECTION_FAILED_PHASE=" + last, file=sys.stderr, flush=True
        )
        raise
    finally:
        try:
            try:
                runtime.check_connect_logs("before_final_down")
            finally:
                runtime.down(volumes=True)
                if managed:
                    isolated(runtime)
        except Exception:
            if not failed:
                raise


def main():
    """使い捨ての同一repo runnerと、正規fixture引数だけを許す。"""
    base.hosted()
    base.check(
        len(sys.argv) == 5
        or (len(sys.argv) == 6 and sys.argv[5] == "namespace")
    )
    location, port, site, tls = sys.argv[1:5]
    managed = len(sys.argv) == 6
    directory = Path(location)
    base.check(
        directory.is_dir()
        and port.isdecimal()
        and 0 < int(port) <= 65535
        and bool(re.fullmatch(r"foundation-r-sqlserver-[0-9a-f]{16}", site))
        and tls in {"poc", "verified"},
        "CDC_SELECTION_FIXTURE_INPUT_INVALID",
    )
    base.require_sql_fixture(site, port)
    audit = base.SecretAudit(
        "Aa9!" + token_hex(24),
        "Aa9!" + token_hex(24),
        None if tls == "poc" else token_hex(24),
    )
    audit.rest_methods["PUT"] = {"request": 0, "response": 0}
    base.ACTIVE_SECRET_AUDIT = audit
    stdout, stderr = sys.stdout, sys.stderr
    try:
        with (
            redirect_stdout(base.GuardedText(stdout, audit, "stdout_match")),
            redirect_stderr(base.GuardedText(stderr, audit, "stderr_match")),
        ):
            verify_selection(
                directory,
                port,
                site,
                poc=tls == "poc",
                audit=audit,
                managed=managed,
            )
    finally:
        base.ACTIVE_SECRET_AUDIT = None
        print(
            "CDC_SELECTION_PRIVATE_EVIDENCE=" + audit.receipt(),
            file=stdout,
            flush=True,
        )


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == [CLI]:
            raise SystemExit(guarded_cli())
        main()
    except base.FixtureError as error:
        print(f"CDC_SELECTION_FIXTURE_ERROR={error}", file=sys.stderr)
        raise SystemExit(1) from None
    except Exception as error:
        print(
            f"CDC_SELECTION_FIXTURE_ERROR={base.safe_failure(error)}",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
