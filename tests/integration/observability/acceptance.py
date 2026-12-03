"""Foundation R互換の監視追加構成をGitHub-hosted合成環境だけで検証する。"""

import base64
import json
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


def run(*args, label="OBS_COMMAND_FAILED"):
    """引数と出力をログに流さず、固定コマンドの成否を返す。"""
    result = subprocess.run(
        args,
        check=False,
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=300,
    )
    if result.returncode != 0:
        publish_markers(result.stdout + result.stderr)
        raise RuntimeError(label)
    return result.stdout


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
    bindings = {
        "prometheus": (
            "collectors.yml",
            "/etc/prometheus/infrastructure-targets/collectors.yml",
        ),
        "grafana": (
            "infrastructure.json",
            "/etc/lakehouse/dashboards/infrastructure.json",
        ),
    }
    for name, service in base["services"].items():
        expected = dict(service)
        if name in bindings:
            filename, target = bindings[name]
            expected["volumes"] = [
                *service["volumes"],
                {
                    "type": "bind",
                    "source": str(ROOT / "infra/observability" / filename),
                    "target": target,
                    "read_only": True,
                    "bind": {"create_host_path": False},
                },
            ]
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


def assert_live(compose, auth):
    """取得されたCPU・メモリと既存Grafanaの認証・表示定義を照合する。"""
    route = "/api/dashboards/uid/" + DASHBOARD
    check(request(route)[0] == 401, "OBS_EXPECTED_AUTH")
    status, payload = request(route, auth)
    check(
        status == 200 and payload["dashboard"]["uid"] == DASHBOARD,
        "OBS_DASHBOARD_NOT_LOADED",
    )

    def query(expression):
        """内部Prometheusの評価結果を既存コンテナ内から読む。"""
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
            "http://127.0.0.1:9090/api/v1/query?"
            + urlencode({"query": expression}),
        )
        return json.loads(raw)["data"]["result"]

    queries = (
        'up{job="infra-vm"} == 1',
        'up{job="infra-container-fixture"} == 1',
        'node_cpu_seconds_total{job="infra-vm"}',
        'node_memory_MemTotal_bytes{job="infra-vm"} > 0',
        "container_cpu_usage_seconds_total"
        '{job="infra-container-fixture",id="/"}',
        "container_memory_working_set_bytes"
        '{job="infra-container-fixture",id="/"} > 0',
    )
    for expression in queries:
        wait_for(lambda: bool(query(expression)), "OBS_SCRAPE_MISSING")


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
            "native/setup.py",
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
        overlay = (*base, "-f", "compose.observability.yaml")
        validate_config(
            json.loads(run(*base, "config", "--format", "json")),
            json.loads(run(*overlay, "config", "--format", "json")),
        )
        try:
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
