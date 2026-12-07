"""GitHub-hosted runnerの合成KafkaでCDC UIの正常系を確認する。"""

import argparse
import http.cookiejar
import json
import os
import platform
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from scripts import cdc_ui, cdc_ui_scan
from scripts.cdc_infrastructure_images import (
    ImageError,
    require_manifest_descriptor,
)

HERE = Path(__file__).resolve().parent
UI = cdc_ui.REPOSITORY / "poc/compose.cdc.ui.yaml"
UI_MANIFEST = cdc_ui_scan.IMAGE.split("@", 1)[1]
UI_REF = "ghcr.io/kafbat/kafka-ui@" + UI_MANIFEST
INGRESS_SERVICE = "cdc-ui-ingress"
HEALTH_TEST = [
    "CMD",
    "wget",
    "-Y",
    "off",
    "-q",
    "-O",
    "/dev/null",
    "http://127.0.0.1:8080/actuator/health",
]
# 合成コンテナ自身の閉じたポート。外部ネットワークへは接続しない。
PROXY_SENTINEL = "http://127.0.0.1:1"
PROXY_FIXTURE_ENV = {
    "HTTP_PROXY": PROXY_SENTINEL,
    "HTTPS_PROXY": PROXY_SENTINEL,
    "http_proxy": PROXY_SENTINEL,
    "https_proxy": PROXY_SENTINEL,
    "NO_PROXY": "",
    "no_proxy": "",
}
BROKER = HERE / "compose.broker.yaml"
SERVICE = "synthetic-broker"
CLUSTER = "Foundation R CDC"
BASE = "/api/clusters/" + urllib.parse.quote(CLUSTER, safe="")
URL = "http://127.0.0.1:18513"
TOPIC = "poc-ui-synthetic"
GROUP = "poc-ui-synthetic-group"
KEY = "synthetic-key"
VALUE = '{"kind":"synthetic","value":1}'
LAG_VALUE = b"synthetic-lag-record"
STOPPED_VALUE = b"synthetic-while-ui-stopped"
RECORD_FORMAT = (
    "--formatter-property",
    "print.partition=true",
    "--formatter-property",
    "print.offset=true",
    "--formatter-property",
    "print.value=true",
)
# 実装で返すステータスはTypeSpecの201/void宣言ではなく200。
CREATE_TOPIC_STATUS = 200
PRODUCE_MESSAGE_STATUS = 200
STRING_SERDE = "String"
READ_MESSAGES_QUERY = (
    "/messages/v2?mode=EARLIEST&partitions=0&limit=1"
    "&keySerde=String&valueSerde=String"
)
CLIENT_IMAGE = (
    "docker.io/library/python:3.14-slim@sha256:"
    "22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b"
)
HEADERS = {"fixture-header": "fixture-value"}
ANALOGS = (
    "fixture-connect-config",
    "fixture-connect-offset",
    "fixture-connect-status",
    "fixture-schema-history",
    "fixture-cdc-changes",
)


class AcceptanceError(RuntimeError):
    """CIには固定ラベルだけを返し、資格情報や応答を表示しない。"""


def require(check, label):
    """必須条件の欠落をスキップしない。"""
    if not check:
        raise AcceptanceError(label)


def wait_for(probe, label, timeout=90):
    """起動・メタデータ反映・lag計算を待つ。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if result := probe():
                return result
        except (AcceptanceError, OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(2)
    raise AcceptanceError(label)


def identity_diagnostic(code, ident, os_name=None, architecture=None):
    """公開済みdigest・既知のplatform以外を出力しない。"""
    safe_id = (
        ident
        if ident
        in (
            UI_MANIFEST,
            cdc_ui_scan.CONFIG,
            cdc_ui_scan.INGRESS_MANIFEST,
            cdc_ui_scan.INGRESS_CONFIG,
        )
        else "other"
    )
    safe_os = os_name if os_name == "linux" else "other"
    safe_arch = architecture if architecture in ("amd64", "arm64") else "other"
    return f"{code} id={safe_id} os={safe_os} arch={safe_arch}"


def verify_pulled_identity(observed, *, ingress=False):
    """containerdのmanifest IDと従来ストアのconfig IDを個別に照合する。"""
    manifest = cdc_ui_scan.INGRESS_MANIFEST if ingress else UI_MANIFEST
    config = cdc_ui_scan.INGRESS_CONFIG if ingress else cdc_ui_scan.CONFIG
    refs = cdc_ui_scan.INGRESS_REFS if ingress else {UI_REF}
    ident = observed.get("Id")
    descriptor = observed.get("Descriptor")
    os_name = observed.get("Os")
    architecture = observed.get("Architecture")
    label = identity_diagnostic(
        "INGRESS_EXACT_AMD64_DIGEST" if ingress else "UI_EXACT_AMD64_DIGEST",
        ident,
        os_name,
        architecture,
    )
    require(
        (os_name, architecture) == ("linux", "amd64")
        and isinstance(observed.get("RepoDigests"), list)
        and bool(refs.intersection(observed["RepoDigests"]))
        and ident in (manifest, config),
        label,
    )
    # manifest IDの場合は、Dockerが記録した実行manifestも必須。
    # config IDの従来ストアはdescriptorを公開しないことがある。
    if ident == manifest or descriptor is not None:
        try:
            require_manifest_descriptor(
                descriptor, manifest, platform_required=False
            )
        except (ImageError, ValueError):
            raise AcceptanceError(label) from None
    return ident, descriptor is not None


def verify_running_identity(observed, receipt, reference, *, ingress=False):
    """実際に起動したサービスをpull済みの固定イメージと結合する。"""
    manifest = cdc_ui_scan.INGRESS_MANIFEST if ingress else UI_MANIFEST
    config = cdc_ui_scan.INGRESS_CONFIG if ingress else cdc_ui_scan.CONFIG
    image = cdc_ui_scan.INGRESS_IMAGE if ingress else cdc_ui_scan.IMAGE
    ident = observed.get("Image")
    descriptor = observed.get("ImageManifestDescriptor")
    inspected_id, manifest_witness = receipt
    label = identity_diagnostic(
        "RUNNING_INGRESS_ID" if ingress else "RUNNING_UI_ID", ident
    )
    require(
        reference == image
        and observed.get("Config", {}).get("Image") == reference,
        label,
    )
    if descriptor is not None or manifest_witness:
        try:
            require_manifest_descriptor(
                descriptor, manifest, platform_required=True
            )
        except (ImageError, ValueError):
            raise AcceptanceError(label) from None
        require(ident in (manifest, config), label)
    else:
        require(ident == inspected_id == config, label)


def port_scope(bindings):
    """inspectの公開境界を固定ラベルへ要約する。"""
    expected = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18513"}]}
    if bindings is None:
        return "absent"
    if not isinstance(bindings, dict):
        return "other"
    active = {
        key: value
        for key, value in bindings.items()
        if value not in (None, [])
    }
    if active == expected:
        return "loopback"
    return "other" if active else "absent"


def verify_port_publication(observed, result, *, unpublished=None):
    """要求、実状態とdocker portの三つを照合する。"""
    configured = port_scope(observed.get("HostConfig", {}).get("PortBindings"))
    runtime = port_scope(observed.get("NetworkSettings", {}).get("Ports"))
    lines = result.decode("ascii").splitlines()
    if lines == ["8080/tcp -> 127.0.0.1:18513"]:
        published = "loopback"
    elif not lines:
        published = "absent"
    else:
        published = "other"
    expected = "absent" if unpublished else "loopback"
    code = unpublished or "UI_LOOPBACK_ONLY"
    require(
        (configured, runtime, published) == (expected,) * 3,
        f"{code} config={configured} runtime={runtime} live={published}",
    )


def verify_no_nonloopback_listener():
    """runnerに割り当てられたIPv4アドレスで18513が開いていないことを確認。"""
    addresses = json.loads(
        subprocess.check_output(
            ["ip", "-j", "-4", "address", "show", "scope", "global"],
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    )
    local = {
        address["local"]
        for interface in addresses
        for address in interface.get("addr_info", [])
        if address.get("family") == "inet"
    }
    require(bool(local), "UI_NONLOOPBACK_PROBE_UNAVAILABLE")
    for host in local:
        try:
            with socket.create_connection((host, 18513), timeout=1):
                raise AcceptanceError("UI_NONLOOPBACK_TRANSPORT_OPEN")
        except OSError:
            continue


def check_scan(work):
    """CIでのみ24時間以内の無加工証跡を、両イメージ別に照合する。"""
    record = cdc_ui.runtime_record()
    reports = []
    for name in ("scan.json", "ingress-scan.json"):
        path = work / name
        cdc_ui.private_path(path, directory=False)
        require(path.stat().st_size <= 8 * 1024 * 1024, "SCAN_REPORT_SIZE")
        reports.append(json.loads(path.read_text(encoding="utf-8")))
    cdc_ui_scan.validate_scan(record, reports[0])
    cdc_ui_scan.validate_ingress_scan(reports[1])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """未認証リダイレクトは成功として処理しない。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """リダイレクトを呼び出し元へHTTPエラーとして返す。"""
        return None


class Client:
    """プロキシなしの隔離HTTPクライアントでセッションを分離する。"""

    def __init__(self, url=URL):
        """独立したCookie jarと非リダイレクト設定を構成する。"""
        self.url = url
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.jar),
            NoRedirect(),
        )

    def request(self, route, *, payload=None, form=None, method=None):
        """応答はメモリー内に留め、ログには書かない。"""
        headers = {"Accept": "*/*"}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(
            self.url + route, body, headers, method=method
        )
        try:
            response = self.opener.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.code, response.headers, response.read(2**20)

    def json(self, route, *, payload=None, expected=200):
        """対象のAPIとステータスを明示する。"""
        status, _, body = self.request(route, payload=payload)
        require(status == expected, "HTTP_EXPECTATION")
        return json.loads(body) if body.strip() else None


def authenticate(private_path, url=URL):
    """ログインとCookie属性、初期画面の正常動作を確認する。"""
    values = dict(
        line.split("=", 1)
        for line in private_path.read_text(encoding="ascii").splitlines()
    )
    client = Client(url)
    status, headers, _ = client.request(
        "/login",
        form={
            "username": values[cdc_ui.USERNAME_KEY],
            "password": values[cdc_ui.PASSWORD_KEY],
        },
    )
    require(status in (200, 302, 303), "LOGIN_STATUS")
    cookies = headers.get_all("Set-Cookie", [])
    require(
        any(
            "httponly" in cookie.lower()
            and "samesite=strict" in cookie.lower()
            for cookie in cookies
        ),
        "SESSION_COOKIE",
    )
    status, _, page = client.request("/")
    require(
        status == 200 and b"<html" in page.lower(),
        "AUTHENTICATED_SCREEN",
    )
    return client, values[cdc_ui.PASSWORD_KEY]


def verify_fixture_health(config):
    """Compose出力の各引数と、合成プロキシの上書きを厳密に確認する。"""
    for service in ("cdc-ui", INGRESS_SERVICE):
        definition = config["services"][service]
        require(
            definition["healthcheck"]["test"] == HEALTH_TEST,
            f"HEALTHCHECK_COMPOSE_ARGV service={service}",
        )
        require(
            isinstance(definition["environment"], dict)
            and all(
                definition["environment"].get(name) == value
                for name, value in PROXY_FIXTURE_ENV.items()
            ),
            f"HEALTHCHECK_COMPOSE_PROXY service={service}",
        )


class Fixture:
    """一意のComposeプロジェクトとネットワークを使う合成専用構成。"""

    def __init__(self, work):
        """ジョブの既知の識別子以外をDocker名に使わない。"""
        run = os.environ.get("GITHUB_RUN_ID", "")
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
        require(
            os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY")
            == "hiromura16/lakehouse-foundation-R"
            and platform.system() == "Linux"
            and platform.machine() == "x86_64"
            and re.fullmatch(r"[1-9][0-9]*", run) is not None
            and re.fullmatch(r"[1-9][0-9]*", attempt) is not None,
            "GITHUB_HOSTED_AMD64_ONLY",
        )
        self.work = work
        self.project = f"r-cdc-ui-{run}-{attempt}"
        self.network = f"{self.project}-broker"
        self.client_network = f"{self.project}-browser"
        self.edge_network = f"{self.project}-edge"
        self.ingress_network = f"{self.project}-ingress"
        self.auth = work / "auth"
        runner = Path(os.environ["RUNNER_TEMP"]).resolve()
        require(
            work.resolve() == runner / f"cdc-ui-{run}-{attempt}"
            and work == work.resolve(),
            "FIXTURE_WORK_SCOPE",
        )
        self.override = work / "ui.override.json"
        self.marker = work / "cleanup.ready"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(work),
            "DOCKER_CONFIG": str(work / "docker"),
            "CDC_UI_TEST_NETWORK": self.network,
            "LAKEHOUSE_BIND_IP": "127.0.0.1",
            "CDC_UI_PORT": "18513",
        }

    def docker(self, *args, stdin=None, timeout=120, label=None):
        """コマンド結果は検査用に返し、失敗内容や秘密を出さない。"""
        result = subprocess.run(
            ["docker", *args],
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if "logs" in args else subprocess.PIPE,
            check=False,
            timeout=timeout,
            env=self.env,
            cwd=self.work,
        )
        if label is None:
            label = "FIXTURE_DOCKER_COMMAND"
        require(result.returncode == 0, label)
        return result.stdout

    def compose(self, component, *args, stdin=None, timeout=120):
        """明示した専用プロジェクトの対象サービスだけへ命令する。"""
        files = (
            ["-f", str(BROKER)]
            if component == "broker"
            else ["-f", str(UI), "-f", str(self.override)]
        )
        return self.docker(
            "compose",
            "--project-name",
            f"{self.project}-{component}",
            "--env-file",
            "/dev/null",
            *files,
            *args,
            stdin=stdin,
            timeout=timeout,
            label=f"FIXTURE_{component.upper()}_{args[0].upper()}",
        )

    def kafka(self, tool, *args, stdin=None):
        """ホストへ公開していないbrokerを専用コンテナから操作する。"""
        return self.compose(
            "broker",
            "exec",
            "-T",
            SERVICE,
            f"/opt/kafka/bin/{tool}.sh",
            "--bootstrap-server",
            "cdc-broker:9092",
            *args,
            stdin=stdin,
            timeout=45,
        )

    def identify(self, component, service):
        """名前推定ではなくラベル付きコンテナIDと詳細を照合する。"""
        cid = self.compose(component, "ps", "-q", service).decode().strip()
        require(re.fullmatch(r"[0-9a-f]{64}", cid), "CONTAINER_ID")
        inspected = json.loads(self.docker("inspect", cid))[0]
        labels = inspected["Config"]["Labels"]
        require(
            labels["com.docker.compose.project"]
            == f"{self.project}-{component}"
            and labels["com.docker.compose.service"] == service
            and set(inspected["NetworkSettings"]["Networks"])
            == {
                SERVICE: {self.network},
                "cdc-ui": {self.network, self.edge_network},
                INGRESS_SERVICE: {
                    self.edge_network,
                    self.ingress_network,
                    self.client_network,
                },
            }[service],
            "CONTAINER_SCOPE",
        )
        return inspected

    def prepare(self, image):
        """実定義に合成ネットワークと外部へ出ないプロキシ設定を適用する。"""
        cdc_ui.initialize(self.auth)
        self.env = cdc_ui.compose_environment(self.auth, self.env)
        self.env["CDC_UI_IMAGE"] = image
        self.override.write_text(
            json.dumps(
                {
                    "services": {
                        "cdc-ui": {"environment": PROXY_FIXTURE_ENV},
                        INGRESS_SERVICE: {
                            "environment": PROXY_FIXTURE_ENV,
                            "networks": [
                                "ui_edge",
                                "ui_ingress",
                                "fixture_browser",
                            ],
                        },
                        "fixture-browser": {
                            "image": CLIENT_IMAGE,
                            "platform": "linux/amd64",
                            "user": f"{os.getuid()}:{os.getgid()}",
                            "read_only": True,
                            "cap_drop": ["ALL"],
                            "security_opt": ["no-new-privileges:true"],
                            "networks": ["fixture_browser"],
                            "volumes": [
                                {
                                    "type": "bind",
                                    "source": str(
                                        self.auth / cdc_ui.AUTH_FILE
                                    ),
                                    "target": "/run/fixture/auth.properties",
                                    "read_only": True,
                                },
                                {
                                    "type": "bind",
                                    "source": str(cdc_ui.REPOSITORY),
                                    "target": "/src",
                                    "read_only": True,
                                },
                            ],
                        },
                    },
                    "networks": {
                        "r_cdc_broker": {"name": self.network},
                        "ui_edge": {"name": self.edge_network},
                        "ui_ingress": {"name": self.ingress_network},
                        "fixture_browser": {
                            "name": self.client_network,
                            "internal": True,
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        verify_fixture_health(
            json.loads(self.compose("ui", "config", "--format", "json"))
        )
        self.marker.touch(exist_ok=False)
        self.docker(
            "pull", "--platform", "linux/amd64", CLIENT_IMAGE, timeout=300
        )
        self.docker("pull", "--platform", "linux/amd64", image, timeout=300)
        observed = json.loads(self.docker("image", "inspect", image))[0]
        self.ui_receipt = verify_pulled_identity(observed)
        reference = cdc_ui_scan.INGRESS_IMAGE
        self.docker(
            "pull", "--platform", "linux/amd64", reference, timeout=300
        )
        observed = json.loads(self.docker("image", "inspect", reference))[0]
        self.ingress_receipt = verify_pulled_identity(observed, ingress=True)

    def cleanup(self):
        """自分が作成開始したプロジェクトだけを削除する。"""
        if not self.marker.is_file():
            return
        self.env = cdc_ui.compose_environment(self.auth, self.env)
        self.env["CDC_UI_IMAGE"] = cdc_ui.selected_image("stop")
        failed = False
        for component in ("ui", "broker"):
            try:
                self.compose(
                    component,
                    "down",
                    "--volumes",
                    "--remove-orphans",
                    "--timeout",
                    "15",
                )
            except (AcceptanceError, subprocess.TimeoutExpired):
                failed = True
        require(not failed, "FIXTURE_CLEANUP")
        for component in ("ui", "broker"):
            scoped = (
                f"label=com.docker.compose.project={self.project}-{component}"
            )
            for command in (
                ("ps", "-aq"),
                ("network", "ls", "-q"),
                ("volume", "ls", "-q"),
            ):
                require(
                    not self.docker(*command, "--filter", scoped).strip(),
                    "FIXTURE_SCOPED_RESOURCES_REMAINING",
                )
        print("CDC_UI_SYNTHETIC_CLEANUP_OK")

    def isolated_browser(self):
        """brokerとは別の閉域ネットワークにあるプローブから確認する。"""
        result = self.compose(
            "ui",
            "run",
            "--rm",
            "-T",
            "--no-deps",
            "--workdir",
            "/src",
            "--entrypoint",
            "python",
            "fixture-browser",
            "-B",
            "-m",
            "tests.integration.cdc_ui.acceptance",
            "browser-probe",
            "/run/fixture/auth.properties",
            timeout=90,
        )
        require(
            b"CDC_UI_ISOLATED_BROWSER_OK" in result.splitlines(),
            "ISOLATED_BROWSER_PROBE",
        )

    def verify_health_no_proxy(self, service, observed):
        """実行設定で除外なしのプロキシを確認し、wget両設定を比較する。"""
        config = observed["Config"]
        require(
            config["Healthcheck"]["Test"] == HEALTH_TEST,
            f"HEALTHCHECK_ENGINE_ARGV service={service}",
        )
        active_env = dict(
            entry.split("=", 1) for entry in config["Env"] if "=" in entry
        )
        require(
            all(
                active_env.get(name) == value
                for name, value in PROXY_FIXTURE_ENV.items()
            ),
            f"HEALTHCHECK_ENGINE_PROXY service={service}",
        )
        # 同じURL・wgetで -Y off は成功し、-Y on は閉ポートで失敗する。
        # shellはこの対照試験だけで使い、本番のhealthcheckはCMDで実行する。
        self.compose("ui", "exec", "-T", service, *HEALTH_TEST[1:])
        control = ["on" if item == "off" else item for item in HEALTH_TEST[1:]]
        result = self.compose(
            "ui",
            "exec",
            "-T",
            service,
            "sh",
            "-ec",
            'if "$@" >/dev/null 2>&1; then echo unexpected; '
            "else echo proxy-blocked; fi",
            "health-proxy-control",
            *control,
        )
        require(
            result.splitlines() == [b"proxy-blocked"],
            f"HEALTHCHECK_PROXY_CONTROL service={service}",
        )
        print(f"HEALTHCHECK_PROXY_BYPASS_OK service={service}")

    def select_read_only(self):
        """承認済みの同じ合成UIで、コードから受け渡した閲覧設定を照合する。"""
        self.env = cdc_ui.compose_environment(
            self.auth, self.env, read_only=True
        )
        cdc_ui.validate_read_only_access(
            json.loads(self.compose("ui", "config", "--format", "json"))
        )

    def activate_ui(self):
        """認証付きUIだけを起動する。"""
        self.compose(
            "ui",
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "150",
            INGRESS_SERVICE,
            timeout=180,
        )
        ui = self.identify("ui", "cdc-ui")
        verify_running_identity(ui, self.ui_receipt, self.env["CDC_UI_IMAGE"])
        require(
            ui["State"]["Health"]["Status"] == "healthy",
            "UI_HEALTH_STATUS",
        )
        verify_port_publication(
            ui,
            self.docker("port", ui["Id"], label="UI_PORT_QUERY"),
            unpublished="NO_UI_DIRECT_HOST_PORT",
        )
        proxy = self.identify("ui", INGRESS_SERVICE)
        verify_running_identity(
            proxy,
            self.ingress_receipt,
            cdc_ui_scan.INGRESS_IMAGE,
            ingress=True,
        )
        require(
            proxy["State"]["Health"]["Status"] == "healthy", "INGRESS_HEALTH"
        )
        verify_port_publication(
            proxy, self.docker("port", proxy["Id"], label="INGRESS_PORT_QUERY")
        )
        self.verify_health_no_proxy("cdc-ui", ui)
        self.verify_health_no_proxy(INGRESS_SERVICE, proxy)
        for name, internal in (
            (self.network, True),
            (self.edge_network, True),
            (self.client_network, True),
            (self.ingress_network, False),
        ):
            config = json.loads(
                self.docker(
                    "network", "inspect", name, label="FIXTURE_NETWORK"
                )
            )[0]
            require(
                config["Driver"] == "bridge"
                and config["Internal"] is internal,
                "FIXTURE_NETWORK_ISOLATION",
            )
        require(
            Client().request("/actuator/health")[0] == 200,
            "UI_LOOPBACK_TRANSPORT",
        )
        verify_no_nonloopback_listener()


def matching_cluster(client):
    """合成ネットワークの唯一のクラスタがオンラインになるのを確認する。"""
    clusters = client.json("/api/clusters")
    return (
        len(clusters) == 1
        and clusters[0]["name"] == CLUSTER
        and clusters[0]["status"] == "ONLINE"
        and clusters[0]["brokerCount"] == 1
    )


def require_broker_records(stdout, expected_values, label):
    """Partition/offsetとペイロードを全行照合し、ログには型と件数のみ返す。"""
    lines = stdout.splitlines()
    require(
        len(lines) == len(expected_values),
        f"{label} stdout=count-mismatch lines={len(lines)}",
    )
    for offset, (line, value) in enumerate(zip(lines, expected_values)):
        record = re.fullmatch(
            rb"Partition:([0-9]+)\tOffset:([0-9]+)\t(.+)", line
        )
        require(record is not None, f"{label} stdout=unexpected-format")
        require(
            record[1] == b"0" and record[2] == str(offset).encode(),
            f"{label} stdout=unexpected-position",
        )
        require(record[3] == value, f"{label} stdout=unexpected-value")


def check_write_read(fixture, client, section):
    """UIで試験トピックを作成、送信し、Kafkaの実値と照合する。"""
    topic = client.json(
        BASE + "/topics",
        payload={
            "name": TOPIC,
            "partitions": 1,
            "replicationFactor": 1,
            "configs": {},
        },
        expected=CREATE_TOPIC_STATUS,
    )
    require(topic["name"] == TOPIC, "UI_CREATE_TOPIC")
    route = section + "/messages"
    status, _, _ = client.request(
        route,
        payload={
            "partition": 0,
            "key": KEY,
            "value": VALUE,
            "headers": HEADERS,
            "keySerde": STRING_SERDE,
            "valueSerde": STRING_SERDE,
        },
    )
    require(status == PRODUCE_MESSAGE_STATUS, "UI_PRODUCE_MESSAGE")
    record = (
        fixture.kafka(
            "kafka-console-consumer",
            "--topic",
            TOPIC,
            "--partition",
            "0",
            "--offset",
            "earliest",
            "--max-messages",
            "1",
            "--timeout-ms",
            "10000",
            "--formatter-property",
            "print.timestamp=true",
        )
        .decode()
        .splitlines()[0]
    )
    matcher = re.fullmatch(r"CreateTime:(\d+)\t(.+)", record)
    require(matcher and matcher[2] == VALUE, "BROKER_RECORD_TIMESTAMP")
    status, headers, raw = client.request(
        section + READ_MESSAGES_QUERY,
    )
    require(
        status == 200 and headers.get_content_type() == "text/event-stream",
        "MESSAGE_SSE_TYPE",
    )
    events = [
        json.loads(line[5:].strip())
        for line in raw.decode().splitlines()
        if line.startswith("data:")
    ]
    messages = [
        event["message"] for event in events if event["type"] == "MESSAGE"
    ]
    require(len(messages) == 1, "UI_READ_SINGLE_MESSAGE")
    msg = messages[0]
    details = client.json(section)
    require(
        details["name"] == TOPIC
        and any(
            p["partition"] == 0 and p["offsetMin"] == 0 and p["offsetMax"] == 1
            for p in details.get("partitions", [])
        )
        and bool(client.json(section + "/config")),
        "UI_TOPIC_PARTITION_OFFSETS_AND_CONFIGURATION",
    )
    detected = datetime.fromisoformat(msg["timestamp"])
    require(
        msg["partition"] == 0
        and msg["offset"] == 0
        and msg["key"] == KEY
        and msg["value"] == VALUE
        and msg["headers"] == HEADERS
        and int(detected.timestamp() * 1000) == int(matcher[1]),
        "UI_MESSAGE_FIELDS",
    )


def require_read_only_mutations_denied(client, section):
    """固定版のAPI契約に従い、認証済みの合成変更がすべて403になることを確認する。"""
    group_route = BASE + "/consumer-groups/" + GROUP
    for label, method, route, payload in (
        (
            "TOPIC_CREATE",
            "POST",
            BASE + "/topics",
            {
                "name": TOPIC + "-denied",
                "partitions": 1,
                "replicationFactor": 1,
                "configs": {},
            },
        ),
        (
            "PRODUCE",
            "POST",
            section + "/messages",
            {
                "partition": 0,
                "key": KEY,
                "value": VALUE,
                "keySerde": STRING_SERDE,
                "valueSerde": STRING_SERDE,
            },
        ),
        ("TOPIC_DELETE", "DELETE", section, None),
        ("MESSAGES_PURGE", "DELETE", section + "/messages", None),
        (
            "TOPIC_CONFIG",
            "PATCH",
            section,
            {"configs": {"retention.ms": "60000"}},
        ),
        ("GROUP_DELETE", "DELETE", group_route, None),
        (
            "GROUP_OFFSETS_DELETE",
            "DELETE",
            group_route + "/topics/" + TOPIC,
            None,
        ),
        (
            "GROUP_OFFSETS_RESET",
            "POST",
            group_route + "/offsets",
            {"topic": TOPIC, "resetType": "EARLIEST"},
        ),
    ):
        status, _, _ = client.request(route, payload=payload, method=method)
        require(status == 403, "READ_ONLY_" + label + "_HTTP_" + str(status))


def anonymous_blocked(client):
    """ログインのない画面とKafka情報APIへのアクセスを拒否する。"""
    for route in ("/", "/api/clusters", BASE + "/topics"):
        status, headers, _ = client.request(route)
        require(
            status in (401, 403)
            or status in (302, 303)
            and urllib.parse.urlsplit(headers["Location"]).path == "/login",
            "UNAUTHENTICATED_ACCESS",
        )


def browser_probe(private_path):
    """専用クライアントの名前空間でブラウザー相当の正常系を確認する。"""
    url = "http://cdc-ui-ingress:8080"
    anonymous_blocked(Client(url))
    client, _ = authenticate(private_path, url)
    wait_for(lambda: matching_cluster(client), "ISOLATED_BROWSER_CLUSTER")
    print("CDC_UI_ISOLATED_BROWSER_OK")


def acceptance(fixture, image):
    """副作用を合成資源に限定してUI/CDCの正常系を検査する。"""
    fixture.prepare(image)
    fixture.compose("broker", "up", "-d", SERVICE, timeout=300)
    wait_for(
        lambda: fixture.kafka("kafka-topics", "--list") is not None,
        "BROKER_NOT_READY",
        timeout=120,
    )
    for topic in ANALOGS:
        fixture.kafka(
            "kafka-topics",
            "--create",
            "--topic",
            topic,
            "--partitions",
            "1",
            "--replication-factor",
            "1",
        )
    broker = fixture.identify("broker", SERVICE)
    verify_port_publication(
        broker,
        fixture.docker("port", broker["Id"], label="BROKER_PORT_QUERY"),
        unpublished="NO_BROKER_OR_CONTROLLER_HOST_PORT",
    )
    fixture.activate_ui()
    anonymous_blocked(Client())
    fixture.isolated_browser()
    client, password = authenticate(fixture.auth / cdc_ui.AUTH_FILE)
    wait_for(lambda: matching_cluster(client), "UI_CLUSTER_NOT_ONLINE")
    listed = client.json(BASE + "/topics?showInternal=true")["topics"]
    require(
        {t["name"] for t in listed} == set(ANALOGS),
        "FIXTURE_TOPIC_LIST",
    )
    for topic in ANALOGS:
        shown = client.json(BASE + "/topics/" + topic)
        require(shown["name"] == topic, "FIXTURE_TOPIC_READ_ONLY")
    section = BASE + "/topics/" + TOPIC
    check_write_read(fixture, client, section)
    # Kafka 4.3.2の旧 --consumer-property は廃止警告をstdoutに書く。
    # 現行オプションを使い、グループ購読と厳密なレコード照合を両立する。
    consumed = fixture.kafka(
        "kafka-console-consumer",
        "--topic",
        TOPIC,
        "--group",
        GROUP,
        "--command-property",
        "enable.auto.commit=true",
        "--command-property",
        "auto.commit.interval.ms=100",
        "--from-beginning",
        "--max-messages",
        "1",
        "--timeout-ms",
        "15000",
        *RECORD_FORMAT,
    )
    require_broker_records(
        consumed, (VALUE.encode(),), "FIXTURE_CONSUMER_READ_FIRST"
    )

    def broker_offset_committed():
        """グループの実offsetが定着してから次のレコードを送る。"""
        desc = fixture.kafka(
            "kafka-consumer-groups", "--describe", "--group", GROUP
        ).decode()
        return any(
            values[:6] == [GROUP, TOPIC, "0", "1", "1", "0"]
            for line in desc.splitlines()
            if (values := line.split())
        )

    wait_for(broker_offset_committed, "FIXTURE_CONSUMER_OFFSET_NOT_COMMITTED")
    fixture.kafka(
        "kafka-console-producer",
        "--topic",
        TOPIC,
        stdin=LAG_VALUE + b"\n",
    )

    def group_lag():
        """専用グループの実際の未処理レコードをUIから確認する。"""
        group = client.json(BASE + "/consumer-groups/" + GROUP)
        return group["groupId"] == GROUP and any(
            p["topic"] == TOPIC
            and p["partition"] == 0
            and p["currentOffset"] == 1
            and p["endOffset"] == 2
            and p["consumerLag"] == 1
            for p in group["partitions"]
        )

    wait_for(group_lag, "UI_GROUP_AND_LAG")
    first_ui_log = fixture.compose("ui", "logs", "--no-color")
    fixture.compose("ui", "down", "--timeout", "15")
    fixture.activate_ui()
    client, _ = wait_for(
        lambda: authenticate(fixture.auth / cdc_ui.AUTH_FILE),
        "UI_RESTART_LOGIN",
    )
    wait_for(lambda: matching_cluster(client), "UI_RESTART_CLUSTER")
    require(client.json(section)["name"] == TOPIC, "UI_RESTART_TOPIC")
    # このrunner専用のUIだけを切り替える。運用CLIの二つのprojectは
    # 別々に起動・停止できることをユニットテストで照合する。
    operator_restarted_log = fixture.compose("ui", "logs", "--no-color")
    fixture.compose("ui", "down", "--timeout", "15")
    fixture.select_read_only()
    fixture.activate_ui()
    anonymous_blocked(Client())
    client, _ = authenticate(fixture.auth / cdc_ui.AUTH_FILE)
    wait_for(lambda: matching_cluster(client), "READ_ONLY_CLUSTER")
    listed = client.json(BASE + "/topics?showInternal=true")["topics"]
    require(TOPIC in {t["name"] for t in listed}, "READ_ONLY_TOPIC_LIST")
    details = client.json(section)
    require(
        details["name"] == TOPIC
        and any(
            p["partition"] == 0 and p["offsetMin"] == 0 and p["offsetMax"] == 2
            for p in details["partitions"]
        ),
        "READ_ONLY_PARTITION_OFFSETS",
    )
    status, headers, raw = client.request(section + READ_MESSAGES_QUERY)
    require(
        status == 200 and headers.get_content_type() == "text/event-stream",
        "READ_ONLY_MESSAGE_STREAM",
    )
    events = [
        json.loads(line[5:].strip())
        for line in raw.decode().splitlines()
        if line.startswith("data:")
    ]
    messages = [e["message"] for e in events if e["type"] == "MESSAGE"]
    require(
        len(messages) == 1
        and messages[0]["partition"] == 0
        and messages[0]["offset"] == 0
        and messages[0]["key"] == KEY
        and messages[0]["value"] == VALUE,
        "READ_ONLY_MESSAGE_FIELDS",
    )
    wait_for(group_lag, "READ_ONLY_GROUP_AND_LAG")
    topic_args = ("kafka-topics", "--describe", "--topic", TOPIC)
    config_args = (
        "kafka-configs",
        "--describe",
        "--entity-type",
        "topics",
        "--entity-name",
        TOPIC,
    )
    before_topic = fixture.kafka(*topic_args)
    before_config = fixture.kafka(*config_args)
    require_read_only_mutations_denied(client, section)
    require(
        fixture.kafka(*topic_args) == before_topic
        and fixture.kafka(*config_args) == before_config,
        "READ_ONLY_BROKER_TOPIC_AND_CONFIG_UNCHANGED",
    )
    require(
        any(
            values[:6] == [GROUP, TOPIC, "0", "1", "2", "1"]
            for line in fixture.kafka(
                "kafka-consumer-groups", "--describe", "--group", GROUP
            )
            .decode()
            .splitlines()
            if (values := line.split())
        ),
        "READ_ONLY_BROKER_GROUP_OFFSETS_UNCHANGED",
    )
    wait_for(group_lag, "READ_ONLY_GROUP_UNCHANGED")
    # 旧Cookieも再送し、本当にサーバー側でログアウトしたことを確認する。
    prior_session = list(client.jar)
    require(bool(prior_session), "READ_ONLY_PRE_LOGOUT_SESSION")
    status, headers, _ = client.request("/logout", method="GET")
    require(
        status in (302, 303)
        and urllib.parse.urlsplit(headers.get("Location", "")).path == "/auth",
        "READ_ONLY_LOGOUT",
    )
    anonymous_blocked(client)
    logged_out = Client()
    for cookie in prior_session:
        logged_out.jar.set_cookie(cookie)
    anonymous_blocked(logged_out)
    fresh_client, _ = authenticate(fixture.auth / cdc_ui.AUTH_FILE)
    wait_for(
        lambda: matching_cluster(fresh_client), "READ_ONLY_RELOGIN_CLUSTER"
    )
    require(fresh_client.json(section)["name"] == TOPIC, "READ_ONLY_RELOGIN")
    print("CDC_UI_READ_ONLY_ACCEPTANCE_OK")
    fixture.compose("ui", "stop", INGRESS_SERVICE, "cdc-ui")
    fixture.kafka(
        "kafka-console-producer", "--topic", TOPIC, stdin=STOPPED_VALUE + b"\n"
    )
    records = fixture.kafka(
        "kafka-console-consumer",
        "--topic",
        TOPIC,
        "--partition",
        "0",
        "--offset",
        "earliest",
        "--max-messages",
        "3",
        "--timeout-ms",
        "15000",
        *RECORD_FORMAT,
    )
    require_broker_records(
        records,
        (VALUE.encode(), LAG_VALUE, STOPPED_VALUE),
        "BROKER_INDEPENDENT_WHILE_UI_STOPPED",
    )
    current = fixture.identify("broker", SERVICE)
    require(broker["Id"] == current["Id"], "BROKER_NOT_RECREATED")
    require(
        set(fixture.kafka("kafka-topics", "--list").decode().splitlines())
        == {*ANALOGS, TOPIC, "__consumer_offsets"},
        "NO_FOREIGN_TOPICS",
    )
    logs = (
        first_ui_log
        + operator_restarted_log
        + b"".join(
            fixture.compose(component, "logs", "--no-color")
            for component in ("ui", "broker")
        )
    )
    require(password.encode() not in logs, "NO_CREDENTIAL_IN_SERVICE_LOGS")
    print("CDC_UI_SYNTHETIC_ACCEPTANCE_OK")


def main():
    """分離されたスキャン・実動作・後片付けフェーズを実行する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("scan", "run", "cleanup", "browser-probe")
    )
    parser.add_argument("work", type=Path)
    options = parser.parse_args()
    try:
        if options.action == "browser-probe":
            browser_probe(options.work)
            return 0
        fixture = Fixture(options.work)
        if options.action == "cleanup":
            fixture.cleanup()
        elif options.action == "run":
            # ランナーだけの起動前提。既存証跡を再照合し、再スキャンしない。
            check_scan(fixture.work)
            image = cdc_ui.selected_image("up", isolated_poc=True)
            acceptance(fixture, image)
        else:
            check_scan(fixture.work)
            print("CDC_UI_SCOPED_IMAGE_SCAN_OK")
    except AcceptanceError as error:
        parser.exit(1, f"CDC_UI_ACCEPTANCE_FAILED {error}\n")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        subprocess.TimeoutExpired,
    ):
        parser.exit(1, "CDC_UI_ACCEPTANCE_FAILED CARDINALITY_OR_LOCAL_GATE\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
