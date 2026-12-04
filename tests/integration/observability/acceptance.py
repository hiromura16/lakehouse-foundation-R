"""Foundation Rの隔離収集追加構成をGitHub-hosted合成環境だけで検証する。"""

import base64
import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[3]
EXPORTERS = {"infra-node", "infra-cadvisor"}
DASHBOARD = "lakehouse-r-infrastructure"
DATASOURCE = "lakehouse-prometheus"
IMAGES = {
    "infra-node": "docker.io/prom/node-exporter:v1.13.1@sha256:"
    "f99f6e8dcad00fb95ff9fe81ceb1e6442fd9b4180f177da02e8437c845d570eb",
    "infra-cadvisor": "ghcr.io/google/cadvisor:v0.61.1@sha256:"
    "9def5b7a01cbf75bad93197bacc08f8e9139223c02083c940dbbd4811a48fb1b",
}
ENDPOINTS = {
    "infra-node": (
        "9100",
        "infra-vm",
        (
            "node_cpu_seconds_total",
            "node_memory_MemAvailable_bytes",
            "node_filesystem_avail_bytes",
            "node_network_receive_bytes_total",
            "node_network_transmit_bytes_total",
        ),
    ),
    "infra-cadvisor": (
        "8080",
        "infra-container-fixture",
        (
            "container_cpu_usage_seconds_total",
            "container_memory_working_set_bytes",
            "container_network_receive_bytes_total",
            "container_network_transmit_bytes_total",
            "container_last_seen",
        ),
    ),
}
SERVICES = ("prometheus", "grafana", *sorted(EXPORTERS))
ERROR_MARKERS = {
    "PROM_CONFIG_DUPLICATE": ("field scrape_config_files already set",),
    "PROM_CONFIG_FORMAT": ("cannot unmarshal", "error loading config"),
    "CGROUP_ACCESS": ("failed to get cgroup", "failed to find cgroup"),
    "CGROUP_OR_MOUNT_PERMISSION": (
        "permission denied",
        "read-only file system",
    ),
    "PORT_IN_USE": ("address already in use", "port is already allocated"),
    "IMAGE_PULL_OR_REGISTRY": (
        "manifest unknown",
        "toomanyrequests",
        "failed to resolve reference",
        "pull access denied",
    ),
}
STATES = {"created", "running", "paused", "restarting", "exited", "dead"}
HEALTH = {"starting", "unhealthy", "healthy", ""}
HTTP = build_opener(ProxyHandler({}))


def check(condition, label):
    """例外にレスポンス・設定値・秘密を含めない。"""
    if not condition:
        raise RuntimeError(label)


def run(*args, label="OBS_COMMAND_FAILED", output_pair=False, timeout=300):
    """引数と出力をログに流さず、固定コマンドの成否を返す。"""
    result = subprocess.run(
        args,
        check=False,
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        publish_markers(result.stdout + result.stderr)
        raise RuntimeError(label)
    return (result.stdout, result.stderr) if output_pair else result.stdout


def publish_markers(output):
    """受け取った生出力を表示せず、既知の分類名のみを出す。"""
    normalized = output.lower()
    for code, markers in ERROR_MARKERS.items():
        if any(marker in normalized for marker in markers):
            print("OBS_DIAGNOSTIC=" + code, flush=True)


def publish_states(compose):
    """合成サービスの状態だけを表示。env、ログ本文、URLは出さない。"""
    try:
        raw = run(
            *compose,
            "ps",
            "--all",
            "--format",
            "json",
            *SERVICES,
            label="OBS_INSPECT_STATE",
        )
        raw = raw.strip()
        rows = (
            json.loads(raw)
            if raw.startswith("[")
            else [json.loads(line) for line in raw.splitlines()]
        )
        for row in rows:
            name = row.get("Service")
            state = row.get("State", "")
            health = row.get("Health", "")
            exit_code = row.get("ExitCode", 0)
            if (
                name in SERVICES
                and state in STATES
                and health in HEALTH
                and type(exit_code) is int
                and 0 <= exit_code <= 255
            ):
                print(
                    f"OBS_STATE={name}:{state}:{health or 'none'}:{exit_code}",
                    flush=True,
                )
        result = run(
            *compose,
            "logs",
            "--no-color",
            "--tail",
            "60",
            *SERVICES,
            label="OBS_INSPECT_LOG",
        )
        publish_markers(result)
    except (OSError, subprocess.TimeoutExpired, ValueError, RuntimeError):
        print("OBS_DIAGNOSTIC=UNAVAILABLE", flush=True)


def request(route, auth=None):
    """Grafanaの既存認証付きループバック経路を検査する。"""
    headers = {"Authorization": auth} if auth else {}
    url = "http://127.0.0.1:18501" + route
    try:
        with HTTP.open(Request(url, headers=headers), timeout=5) as res:
            return res.status, json.load(res)
    except HTTPError as exc:
        return exc.code, None


def validate_config(base, overlay):
    """既存サービスの認証・公開ポートを変えないことを確認する。"""
    check(
        set(overlay["services"]) == set(base["services"]) | EXPORTERS,
        "OBS_SERVICE_SCOPE",
    )
    for name, service in base["services"].items():
        expected = dict(service)
        if name in {"prometheus", "grafana"}:
            expected["build"] = {
                **service["build"],
                "args": {
                    **service["build"].get("args", {}),
                    "INFRA_COLLECTORS": "1",
                },
            }
        if name == "prometheus":
            expected["networks"] = {
                **service["networks"],
                "infrastructure_metrics": {},
            }
        check(
            overlay["services"][name] == expected,
            "OBS_STANDARD_CHANGED:" + name,
        )
    rendered_networks = dict(overlay["networks"])
    isolated = dict(rendered_networks["infrastructure_metrics"])
    if isolated.get("ipam") == {}:
        del isolated["ipam"]
    rendered_networks["infrastructure_metrics"] = isolated
    check(
        rendered_networks
        == {
            **base["networks"],
            "infrastructure_metrics": {
                "name": base["name"] + "_infrastructure_metrics",
                "internal": True,
            },
        }
        and overlay["volumes"] == base["volumes"],
        "OBS_UNEXPECTED_RESOURCES",
    )
    for name in EXPORTERS:
        service = overlay["services"][name]
        check(
            set(service["networks"]) == {"infrastructure_metrics"}
            and service["image"] == IMAGES[name]
            and service["read_only"] is True
            and service["cap_drop"] == ["ALL"]
            and service["user"] == "65534:65534"
            and not any(
                service.get(key)
                for key in (
                    "ports",
                    "network_mode",
                    "pid",
                    "privileged",
                    "devices",
                    "volumes",
                    "cap_add",
                )
            ),
            "OBS_EXPORTER_PRIVILEGES",
        )


def wait_for(action, label):
    """観測点の初期化を待ち、最後まで未確認なら停止する。"""
    end = time.monotonic() + 60
    while time.monotonic() < end:
        if action():
            return
        time.sleep(2)
    raise RuntimeError(label)


def prometheus_json(compose, path):
    """PrometheusのHTTP応答は閉域コンテナ内のループバックからのみ取得。"""
    raw = run(
        *compose,
        "exec",
        "-T",
        "prometheus",
        "wget",
        "-Y",
        "off",
        "-q",
        "-O",
        "-",
        "http://127.0.0.1:9090" + path,
        label="OBS_PROMETHEUS_API",
        timeout=10,
    )
    return json.loads(raw)["data"]


def query(compose, expression):
    """同じ合成プロジェクトのPrometheusで即時照会する。"""
    return prometheus_json(
        compose, "/api/v1/query?" + urlencode({"query": expression})
    )["result"]


def assert_standard(compose):
    """追加構成なしのPrometheus実体に、二つの取得先が混ざらない。"""
    run(
        *compose,
        "up",
        "-d",
        "--build",
        "--wait",
        "--wait-timeout",
        "90",
        "prometheus",
        label="OBS_STANDARD_UP",
    )
    targets = prometheus_json(compose, "/api/v1/targets?state=active")
    jobs = {entry["scrapePool"] for entry in targets["activeTargets"]}
    extra = {endpoint[1] for endpoint in ENDPOINTS.values()}
    check(
        "native-metrics" in jobs and not extra & jobs, "OBS_STANDARD_TARGETS"
    )
    print("OBS_STANDARD=baseline_target_present_no_infra_targets", flush=True)


def assert_grafana(auth):
    """既存の認証、データソース、追加ダッシュボードを照合する。"""
    route = "/api/dashboards/uid/" + DASHBOARD
    check(request(route)[0] == 401, "OBS_EXPECTED_AUTH")
    status, payload = request(route, auth)
    check(
        status == 200 and payload["dashboard"]["uid"] == DASHBOARD,
        "OBS_DASHBOARD_NOT_LOADED",
    )
    source_route = "/api/datasources/uid/" + DATASOURCE
    check(request(source_route)[0] == 401, "OBS_DATASOURCE_AUTH")
    status, payload = request(source_route, auth)
    check(
        status == 200
        and payload["type"] == "prometheus"
        and payload["url"] == "http://prometheus:9090"
        and payload["access"] == "proxy",
        "OBS_DATASOURCE_NOT_LOADED",
    )
    print("OBS_GRAFANA=authenticated_datasource_and_dashboard", flush=True)


def assert_exporter_identity(compose, name):
    """実行コンテナの固定イメージ参照と非公開ポートを検証する。"""
    container = run(*compose, "ps", "-q", name).strip()
    check(re.fullmatch(r"[0-9a-f]{64}", container), "OBS_CONTAINER_ID")
    info = run(
        "docker",
        "inspect",
        "--type",
        "container",
        "--format",
        "{{json .Config.Image}} {{json .HostConfig.PortBindings}}",
        container,
        label="OBS_EXPORTER_INSPECT",
    ).strip()
    parts = info.split(maxsplit=1)
    check(
        len(parts) == 2
        and json.loads(parts[0]) == IMAGES[name]
        and not json.loads(parts[1]),
        "OBS_RUNTIME_IMAGE_OR_PORT",
    )
    print("OBS_ISOLATED_IMAGE=" + name + " " + IMAGES[name], flush=True)


def finite_value(value):
    """文字列から有限の実試料だけを抽出。NaN、Inf、桁あふれは拒否。"""
    if not isinstance(value, str):
        return None
    try:
        sample = float(value)
    except (ValueError, OverflowError):
        return None
    return sample if math.isfinite(sample) else None


def metrics_body(body, families):
    """生値・ラベルを出さず、型宣言でなく有限試料を使って判定。"""
    names = "|".join(re.escape(name) for name in families)
    pattern = rf"^({names})(?:\{{[^\r\n]*\}})?[ \t]+([^\s]+)"
    matches = re.findall(pattern, body, re.MULTILINE)
    return {name for name, value in matches if finite_value(value) is not None}


def has_sample(rows, labels, requirement=None):
    """取得先ラベルと値を再照合し、空・非有限・他の取得先を拒否。"""
    for row in rows:
        if not isinstance(row, dict):
            continue
        metric = row.get("metric")
        measurement = row.get("value")
        if (
            not isinstance(metric, dict)
            or any(metric.get(key) != value for key, value in labels.items())
            or not isinstance(measurement, list)
            or len(measurement) != 2
        ):
            continue
        value = finite_value(measurement[1])
        if value is not None and (requirement is None or requirement(value)):
            return True
    return False


def validate_metrics_response(headers):
    """リダイレクトやHTTP 200以外は受入結果に認めない。"""
    statuses = re.findall(r"(?m)^\s*HTTP/\S+\s+(\d{3})\b", headers)
    check(statuses == ["200"], "OBS_METRICS_HTTP_STATUS")


def assert_exporter_samples(compose, name, endpoint):
    """実ネットワークの200応答、Prometheus UP、全試料を別々に立証。"""
    port, job, families = endpoint
    instance = f"{name}:{port}"
    base_labels = {"job": job, "instance": instance}
    criteria = f'job="{job}",instance="{instance}"'
    assert_exporter_identity(compose, name)
    wait_for(
        lambda: has_sample(
            query(compose, f"up{{{criteria}}} == 1"),
            base_labels,
            lambda value: value == 1,
        ),
        "OBS_SCRAPE_DOWN:" + name,
    )
    print("OBS_PROMETHEUS_UP=" + name, flush=True)
    body, headers = run(
        *compose,
        "exec",
        "-T",
        "prometheus",
        "wget",
        "-Y",
        "off",
        "-S",
        "-O",
        "-",
        f"http://{name}:{port}/metrics",
        label="OBS_METRICS_HTTP:" + name,
        output_pair=True,
        timeout=10,
    )
    validate_metrics_response(headers)
    print("OBS_METRICS_HTTP_200=" + name, flush=True)
    samples = metrics_body(body, families)
    labels = dict(base_labels)
    if name == "infra-cadvisor":
        criteria += ',id="/"'
        labels["id"] = "/"
    positive = {
        "node_memory_MemAvailable_bytes",
        "node_filesystem_avail_bytes",
        "container_memory_working_set_bytes",
        "container_last_seen",
    }
    complete = True
    for family in families:
        expression = f"{family}{{{criteria}}}"
        if family in positive:
            expression += " > 0"
        finite = has_sample(
            query(compose, expression),
            labels,
            (lambda value: value > 0) if family in positive else None,
        )
        absent = family not in samples or not finite
        if absent:
            complete = False
            print("OBS_SAMPLE_MISSING=" + name + ":" + family, flush=True)
        else:
            print("OBS_SAMPLE_OK=" + name + ":" + family, flush=True)
    check(complete, "OBS_REQUIRED_SAMPLE_MISSING:" + name)


def assert_live(compose, auth):
    """Grafanaと両収集サービスの合成用観測点を照合する。"""
    print("OBS_HOST_WIDE=ci-environment-limited", flush=True)
    assert_grafana(auth)
    for name, endpoint in ENDPOINTS.items():
        assert_exporter_samples(compose, name, endpoint)


def main():
    """固有の合成プロジェクトのみを作成し、同じ範囲だけを破棄する。"""
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    check(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("GITHUB_REPOSITORY")
        == "hiromura16/lakehouse-foundation-R"
        and re.fullmatch("[1-9][0-9]*", run_id) is not None
        and re.fullmatch("[1-9][0-9]*", attempt) is not None,
        "OBS_HOSTED_ONLY",
    )
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as tmp:
        directory = Path(tmp)
        site = directory / "site.env"
        run(
            "python3",
            "setup/initialize_platform.py",
            "--output",
            str(site),
            "--landing",
            str(directory / "landing"),
        )
        values = dict(
            line.split("=", 1)
            for line in site.read_text().splitlines()
            if re.match(r"^[A-Z_]+=", line)
        )
        password = values["GRAFANA_ADMIN_PASSWORD"].strip('"').strip("'")
        auth = (
            "Basic "
            + base64.b64encode(("admin:" + password).encode()).decode()
        )
        base = (
            "docker",
            "compose",
            "--env-file",
            str(site),
            "-p",
            f"obs-r-{run_id}-{attempt}",
            "-f",
            "compose.yaml",
        )
        overlay = (*base, "-f", "tests/compose/compose.observability.yaml")
        baseline = json.loads(run(*base, "config", "--format", "json"))
        validate_config(
            baseline,
            json.loads(run(*overlay, "config", "--format", "json")),
        )
        try:
            assert_standard(base)
            run(
                *overlay,
                "up",
                "-d",
                "--build",
                "--wait",
                "--wait-timeout",
                "150",
                *SERVICES,
                label="OBS_COMPOSE_UP",
            )
            run(
                *overlay,
                "exec",
                "-T",
                "prometheus",
                "promtool",
                "check",
                "config",
                "/etc/prometheus/prometheus.yml",
                label="OBS_PROMTOOL_CONFIG",
            )
            # ブリッジへ接続せず、既存の固定イメージで集計式を評価する。
            run(
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--volume",
                f"{ROOT}:/checks:ro",
                "--workdir",
                "/checks",
                "--entrypoint",
                "/bin/promtool",
                baseline["services"]["prometheus"]["image"],
                "test",
                "rules",
                "tests/integration/observability/host-rules.test.yml",
                label="OBS_HOST_METRIC_RULES",
            )
            print("OBS_HOST_METRIC_RULES_OK", flush=True)
            assert_live(overlay, auth)
        except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError):
            publish_states(overlay)
            try:
                run(
                    *overlay,
                    "down",
                    "--volumes",
                    "--timeout",
                    "10",
                    label="OBS_CLEANUP_FAILED",
                )
            except (RuntimeError, subprocess.TimeoutExpired, OSError):
                print("OBS_DIAGNOSTIC=CLEANUP_FAILED", flush=True)
            raise
        run(
            *overlay,
            "down",
            "--volumes",
            "--timeout",
            "10",
            label="OBS_CLEANUP_FAILED",
        )
        print("OBS_INFRASTRUCTURE_ACCEPTANCE_OK")


if __name__ == "__main__":
    main()
