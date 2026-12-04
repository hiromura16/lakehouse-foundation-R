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

FIRST = "products"
SECOND = "work_orders"
TABLES = (FIRST, SECOND)
DISCOVER = "--discover-isolated-db-schema"
CLI = "--guarded-selection-cli"


def data_topic(table):
    """事前に決めた二つの合成表でだけKafkaデータを読む。"""
    base.check(table in TABLES)
    return f"{base.PREFIX}.{base.DATABASE}.{base.SCHEMA}.{table}"


def write_selection(directory, name, tables):
    """新規の私有ファイルに、合成表だけの正準選定を書く。"""
    base.check(
        name in {"initial", "expanded"} and tuple(tables) in {(FIRST,), TABLES}
    )
    path = directory / f"cdc-table-selection-{name}.json"
    value = {
        "version": 1,
        "database": base.DATABASE,
        "tables": [
            {"schema": base.SCHEMA, "table": table, "enabled": True}
            for table in sorted(tables)
        ],
    }
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(
        os.open(path, flags, 0o600), "w", encoding="utf-8"
    ) as stream:
        json.dump(value, stream, sort_keys=True)
    return path


def guarded_cli():
    """既存GET/POST検査に単一の合成ConnectorのPUT観測だけを足す。"""
    original = rest_probe.rest_route

    def route(args, service, connector, data):
        """PUTでは既存のループバック経路・argv・JSON stdinを限定する。"""
        if "PUT" not in args:
            return original(args, service, connector, data)
        url = "http://127.0.0.1:8083" + f"/connectors/{connector}/config"
        curl = args.index("curl") if "curl" in args else -1
        start = curl - 3
        valid = (
            curl >= 3
            and args.count("curl") == 1
            and args[start:curl] == ["exec", "-T", service]
            and args.count(url) == 1
            and args[-6:]
            == [
                "-X",
                "PUT",
                "-H",
                "Content-Type: application/json",
                "--data-binary",
                "@-",
            ]
            and bool(data)
            and isinstance(data, str)
        )
        if not valid:
            raise rest_probe.SyntheticSecretFound(
                "SYNTHETIC_REST_UNEXPECTED_PUT"
            )
        return "PUT"

    rest_probe.rest_route = route
    rest_probe.METHODS = ("GET", "POST", "PUT")
    del sys.argv[1]
    return rest_probe.main()


def contract(runtime, config, action, *options, timeout=150):
    """実CLIを実行し、観測件数と固定診断だけを外に出す。"""
    audit = base.ACTIVE_SECRET_AUDIT
    reader, writer, *trust = [
        marker.decode("ascii") for marker in audit.markers
    ]
    result = base.captured_run(
        (
            sys.executable,
            str(Path(__file__).resolve()),
            CLI,
            "--env-file",
            str(runtime.private),
            "--table-config",
            str(config),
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
            }
        ).encode("ascii"),
    )
    lines = result.stderr.decode("utf-8", errors="replace").splitlines()
    base.check(lines and lines[-1].startswith(rest_probe.PREFIX))
    audit.merge_contract_receipt(
        json.loads(lines.pop().removeprefix(rest_probe.PREFIX)),
        rest_probe.FIELDS,
    )
    if result.returncode:
        diagnostic = re.fullmatch(
            r"(?:ERROR: )?([A-Z][A-Z_]{2,65})", "\n".join(lines).strip()
        )
        if diagnostic:
            print("CDC_SELECTION_CONTRACT_ERROR=" + diagnostic[1], flush=True)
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
        base.BOOTSTRAP,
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
            *(data_topic(table) for table in TABLES),
            base.HISTORY,
            base.PREFIX + "-connect-offset",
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
        *base.read_arguments(base.HISTORY, 0, count),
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
    partition = {"server": base.PREFIX, "database": base.DATABASE}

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
    columns = base.CONTRACT.TABLES[SECOND]
    fields = ",".join(f"[{column.name}]" for column in columns)
    placeholders = ",".join("%s" for _ in columns)
    return base.execute(
        writer,
        f"INSERT [{base.SCHEMA}].[{SECOND}] ({fields}) "
        f"VALUES ({placeholders})",
        (key, *(base.typed_fixture(column) for column in columns[1:])),
    )


def second_change(runtime, key):
    """選定追加前の行が再スナップショットされず、追加後のcが届く。"""
    topic = data_topic(SECOND)
    count = base.poll(
        lambda: runtime.high(topic), lambda high: high >= 1, seconds=90
    )
    base.check(count == 1, "CDC_SELECTION_SECOND_EVENT_COUNT")
    raw = runtime.read_data(topic, count)
    raw_key, separator, raw_value = raw.strip().partition(b"\t")
    pk = base.CONTRACT.TABLES[SECOND][0].name
    base.check(separator == b"\t", "CDC_SELECTION_SECOND_ENVELOPE")
    identity, record = json.loads(raw_key), json.loads(raw_value)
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
    for project in (base.PROJECT, base.PREFIX):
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
                    "name=^" + base.PREFIX + "_",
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
    base.product(writer, "insert", one, "selection before insert")
    expected.append((one, "c", None, "selection before insert"))
    base.assert_events(runtime, expected)
    base.product(writer, "update", one, "selection before update")
    expected.append(
        (one, "u", "selection before insert", "selection before update")
    )
    base.assert_events(runtime, expected)
    base.product(writer, "delete", one)
    expected += [
        (one, "d", "selection before update", None),
        (one, "t", None, None),
    ]
    return expected, durable(runtime, base.assert_events(runtime, expected))


def verify_selection(directory, port, site, *, poc, audit):
    """正準な合成CDCの一表→二表と継続性を新規隔離環境だけで検査する。"""
    first_cfg = write_selection(directory, "initial", (FIRST,))
    expanded_cfg = write_selection(directory, "expanded", TABLES)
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
    settings = base.create_env(directory, reader, found, trust, poc=poc)
    runtime = base.Runtime(settings, site, found, poc=poc)
    isolated(runtime)
    last = "PLAN"
    failed = False
    try:
        first = data_topic(FIRST)
        second = data_topic(SECOND)
        plan = contract(runtime, first_cfg, "plan")
        base.check(set(plan["expected_data_topics"]) == {first})
        last = "INITIALIZE"
        base.stage("TABLE_SELECTION_ONE")
        runtime.compose("up", "-d", "--pull", "never", base.BROKER)
        base.prepare_and_start_worker(
            runtime.compose,
            lambda: contract(runtime, first_cfg, "topics", "--initialize"),
            runtime.attach,
            base.CONNECT,
        )
        contract(runtime, first_cfg, "register", "--initialize", DISCOVER)
        audit.phase = "registered"
        expected, before_offset = first_flow(runtime, writer)
        existing = topic_names(runtime)
        base.check(
            {name for name in existing if name.startswith(base.PREFIX + ".")}
            == {first},
            "CDC_SELECTION_ONE_TABLE_ONLY",
        )
        identities = tuple(
            topic_id(runtime, topic)
            for topic in (first, base.HISTORY, base.PREFIX + "-connect-offset")
        )
        runtime_ids = tuple(
            runtime.started(service) for service in (base.BROKER, base.CONNECT)
        )
        history_high = runtime.high(base.HISTORY)
        old_history = history_prefix(runtime, history_high)
        old_config = runtime.rest(f"/connectors/{base.CONNECTOR}/config")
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
        running = runtime.rest(f"/connectors/{base.CONNECTOR}/config")
        selection_field = "table.include.list"
        base.check(
            set(running[selection_field].split(","))
            == {rf"{base.SCHEMA}\.{table}" for table in TABLES}
            and {
                key: value
                for key, value in running.items()
                if key != selection_field
            }
            == {
                key: value
                for key, value in old_config.items()
                if key != selection_field
            },
            "CDC_SELECTION_CONNECTOR_DRIFT",
        )
        last = "CONTINUITY"
        base.stage("TABLE_SELECTION_POST_UPDATE")
        key = base.FIXTURE_IDS[2]
        insert_second(writer, key)
        second_lsn = second_change(runtime, key)
        base.product(writer, "insert", key, "selection after update")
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
                    base.HISTORY,
                    base.PREFIX + "-connect-offset",
                )
            )
            and runtime.high(base.HISTORY) >= history_high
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
            and runtime.rest("/connectors") == [base.CONNECTOR]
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
        except Exception:
            if not failed:
                raise


def main():
    """使い捨ての同一repo runnerと、正規fixture引数だけを許す。"""
    base.hosted()
    base.check(len(sys.argv) == 5)
    location, port, site, tls = sys.argv[1:]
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
                directory, port, site, poc=tls == "poc", audit=audit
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
