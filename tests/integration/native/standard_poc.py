"""隔離CI専用。プロキシを転送せず、ループバックへの誤接続だけを数える。"""

import argparse
import json
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from stat import S_IMODE
from urllib.parse import urlsplit

ROLES = (
    "blackbox",
    "prometheus",
    "grafana",
    "read-api",
    "health-relay",
    "ops-proxy",
    "tools-portal",
    "alertmanager",
)
SENTINEL = "probe-proxy"
PORT = 18080
COUNT = Path("/tmp/proxy-loopback-count")
EXPLORER_COUNT = Path("/tmp/proxy-explorer-count")
PYTHON = (
    "docker.io/library/python:3.14-slim@sha256:"
    "22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b"
)


class ProbeRecorder(BaseHTTPRequestHandler):
    """テスト用の内部ネットワークにだけ応答し、宛先に転送しない。"""

    def reject(self, host):
        """固定の対象を数え、リクエストを転送・出力しない。"""
        if host in {"127.0.0.1", "localhost", "::1"}:
            count = COUNT
        elif host in {"influxdb3", "influx-explorer"}:
            count = EXPLORER_COUNT
        else:
            count = None
        if count:
            with count.open("a", encoding="ascii") as stream:
                stream.write("1\n")
        self.send_response_only(502)
        self.end_headers()

    def do_GET(self):
        self.reject(urlsplit(self.path).hostname)

    def do_POST(self):
        self.reject(urlsplit(self.path).hostname)

    def do_CONNECT(self):
        self.reject(urlsplit("//" + self.path).hostname)

    def log_message(self, format, *args):
        """リクエスト内容は記録しない。"""


def fixture(stage):
    """必要なサービスにだけ通常のプロキシ変数を設定する。"""
    selected = ROLES[: {"gui": 6, "tools": 7, "alerting": 8}[stage]]
    internal = "proxy_probe"
    script = "./tests/integration/native/standard_poc.py"
    proxy = f"http://{SENTINEL}:{PORT}"
    # Compose内の実在サービスは遠回りさせず、ループバックだけ除外しない。
    no_proxy = ",".join(
        (
            "lakehouse",
            "catalog",
            "catalog-db",
            "storage",
            "blackbox",
            "prometheus",
            "grafana",
            "read-api",
            "health-relay",
            "data-browser",
            "ops-proxy",
            "tools-portal",
            "influxdb3",
            "influx-explorer",
            "openobserve",
            "alertmanager",
            SENTINEL,
        )
    )
    environment = {
        "http_proxy": proxy,
        "https_proxy": proxy,
        "HTTP_PROXY": proxy,
        "HTTPS_PROXY": proxy,
        "no_proxy": no_proxy,
        "NO_PROXY": no_proxy,
    }
    services = {
        role: {"environment": environment, "networks": {internal: {}}}
        for role in selected
    }
    if stage in {"tools", "alerting"}:
        # no_proxy/NO_PROXYは本体の展開値を使い、CI側から補完しない。
        services["influx-explorer"] = {
            "environment": {
                key: value
                for key, value in environment.items()
                if key.lower() != "no_proxy"
            },
            "networks": {internal: {}},
            "depends_on": {SENTINEL: {"condition": "service_healthy"}},
        }
    services[SENTINEL] = {
        "image": PYTHON,
        "user": "65534:65534",
        "command": ["python", "/probe.py", "serve"],
        "configs": [{"source": "proxy_probe_script", "target": "/probe.py"}],
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "networks": {internal: {}},
        "tmpfs": ["/tmp:rw,nosuid,nodev,noexec,size=1m,mode=1777"],
        "mem_limit": "64m",
        "healthcheck": {
            "test": [
                "CMD",
                "python",
                "-c",
                "import socket; socket.create_connection"
                f"(('localhost',{PORT}),1).close()",
            ],
            "interval": "2s",
            "timeout": "2s",
            "retries": 10,
        },
    }
    # --waitの完了前でも、対象健全性の判定より先にプロキシを待つ。
    for role in selected:
        services[role]["depends_on"] = {
            SENTINEL: {"condition": "service_healthy"},
        }
    return {
        "services": services,
        "configs": {"proxy_probe_script": {"file": script}},
        "networks": {internal: {"internal": True}},
    }


def state(container, template):
    """Dockerから状態だけを取得し、秘密値を含む設定は取得しない。"""
    return subprocess.check_output(
        ["docker", "inspect", "--format", template, container],
        text=True,
        timeout=15,
    ).strip()


def require_ready(role, container):
    """Explorerの再起動後、起動中に限って同じコンテナを再確認。"""
    template = (
        "{{.State.Status}} {{if .State.Health}}"
        "{{.State.Health.Status}}{{else}}none{{end}}"
    )
    status = state(container, template)
    if role == "influx-explorer":
        # healthcheckがない版は、引き続き入口のHTTP検査で確認する。
        if status == "running none":
            return
        # healthcheck付きの版ではstartingからhealthyへの遷移が必要。
        for _ in range(30):
            if status != "running starting":
                break
            time.sleep(1)
            status = state(container, template)
    if status != "running healthy":
        raise ValueError(f"SERVICE_NOT_READY={role}")


def verify(compose):
    """各サービスのヘルスと、プロキシが実際に誤接続を数えることを照合。"""

    def compose_read(*args):
        return subprocess.check_output(
            [*compose, *args], text=True, timeout=30
        ).strip()

    migrate = compose_read("ps", "-a", "-q", "catalog-migrate")
    if state(migrate, "{{.State.Status}} {{.State.ExitCode}}") != "exited 0":
        raise ValueError("CATALOG_MIGRATE_NOT_COMPLETE")
    intended = set(compose_read("config", "--services").splitlines())
    if not {*ROLES, "catalog-migrate", "observe-forwarder"} <= intended:
        raise ValueError("INCOMPLETE_STANDARD_PROFILE")
    intended.remove("catalog-migrate")
    for role in sorted(intended):
        container = compose_read("ps", "-q", role)
        require_ready(role, container)
    print(f"常駐{len(intended)}サービスのDocker状態を照合しました。")
    before = compose_read(
        "exec", "-T", SENTINEL, "python", "/probe.py", "count"
    )
    if before != "0":
        raise ValueError("LOOPBACK_PROXY_CONNECTION_DETECTED")
    # 対照試験。安全なヘルスURLに限り、補正なしのwgetを一回だけ実行。
    control = subprocess.run(
        [
            *compose,
            "exec",
            "-T",
            "blackbox",
            "wget",
            "-q",
            "-O",
            "/dev/null",
            "http://127.0.0.1:9115/-/healthy",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=15,
    )
    after = compose_read(
        "exec", "-T", SENTINEL, "python", "/probe.py", "count"
    )
    if control.returncode != 0 and after == "1":
        print("8プローブ正常・誤接続0・対照試験1・catalog-migrate終了0")
        return
    raise ValueError("PROXY_POSITIVE_CONTROL_FAILED")


def verify_provision(path):
    """API発行値だけを0600で保存し、CLIを再実行しても保つか試す。"""
    from monitoring.openobserve.client import local_api

    directory = Path(path)
    saved = directory / "observe-passcode"
    before = saved.stat()
    file_value = saved.read_bytes()
    issued = local_api(directory, 18508)("/passcode")["data"]["passcode"]
    if not issued or file_value != (issued + "\n").encode():
        raise ValueError("OBSERVE_PASSCODE_NOT_API_ISSUED")
    if S_IMODE(before.st_mode) != 0o600:
        raise ValueError("OBSERVE_PASSCODE_NOT_PRIVATE")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "setup.configure_openobserve",
            "--directory",
            path,
            "--port",
            "18508",
        ],
        check=True,
        timeout=45,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    after = saved.stat()
    if (before.st_ino, before.st_mtime_ns, before.st_mode) != (
        after.st_ino,
        after.st_mtime_ns,
        after.st_mode,
    ) or saved.read_bytes() != file_value:
        raise ValueError("OBSERVE_PASSCODE_OVERWRITTEN")
    print("OpenObserveのAPI発行・0600・再実行時の非上書きを確認しました。")


def verify_bind(ip, profile, mode):
    """実際に展開した公開先を本運用・PoC別に照合する。

    Args:
        ip: API・Grafana・追加の認証付きサービスに設定したIPv4アドレス。
        profile: メトリクス転送を有効とするならon、無効ならoff。
        mode: 本運用のruntime、または診断ポート付きのpoc。
    """
    services = json.load(sys.stdin)["services"]
    ports = [
        (value["host_ip"], int(value["published"]))
        for service in services.values()
        for value in service.get("ports", [])
    ]
    published = [(ip, port) for port in (18501, 18502, 18508, 18510)]
    loopback = (18503, 18506, 18509)
    if mode == "poc":
        loopback += (18504, 18505)
    published.extend(("127.0.0.1", port) for port in loopback)
    if sorted(ports) != sorted(published):
        raise ValueError("STANDARD_COMPOSE_PORT_MISMATCH")
    if ("observe-forwarder" in services) != (profile == "on"):
        raise ValueError("TOOLS_METRICS_PROFILE_MISMATCH")
    print(
        f"{mode}の{len(published)}公開ポートと転送プロファイルを確認しました。"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "serve",
            "count",
            "count-explorer",
            "fixture",
            "verify",
            "verify-provision",
            "verify-bind",
        ),
    )
    parser.add_argument("values", nargs="*")
    args = parser.parse_args()
    if args.action == "serve":
        HTTPServer(("0.0.0.0", PORT), ProbeRecorder).serve_forever()
    elif args.action in {"count", "count-explorer"}:
        path = COUNT if args.action == "count" else EXPLORER_COUNT
        print(len(path.read_text().splitlines()) if path.exists() else 0)
    elif args.action == "fixture":
        print(json.dumps(fixture(*args.values)))
    elif args.action == "verify-provision":
        verify_provision(*args.values)
    elif args.action == "verify-bind":
        verify_bind(*args.values)
    else:
        verify(args.values)


if __name__ == "__main__":
    main()
