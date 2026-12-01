"""公開ゲート付きExplorer 1.12.0を合成データと内部プロキシで確認する。"""

import argparse
import base64
import json
import os
import re
import subprocess
import time
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import (
    HTTPCookieProcessor,
    ProxyHandler,
    Request,
    build_opener,
)

from native.tools.demo import NoRedirect

ORIGIN = "http://127.0.0.1:18509"
CORE = "http://influxdb3:8181"
UI_HEALTH = "http://influx-explorer:8080/api/health"
SERVER = "Foundation synthetic"
DATABASE = "foundation_demo"
SQL = (
    "SELECT celsius FROM temperature WHERE device='demo-press' "
    "ORDER BY time DESC LIMIT 3"
)
# 固定Explorer 1.12.0の同梱UIと同じ設定・選択・SQL API。
SERVERS = "/api/server-config"
QUERY = "/api/query?limit=3&page=1"
BYPASS = "influxdb3,influx-explorer"
UPPER = "ci-upper.invalid,ci-common.invalid,localhost,127.0.0.1,::1"
LOWER = "ci-lower.invalid,ci-common.invalid,localhost,127.0.0.1,::1"


def compose(*args):
    """隔離CIの公開Composeを使い、サービス出力をログに残さない。"""
    return subprocess.check_output(
        ["docker", "compose", *args],
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=45,
    ).strip()


def check_model(model, upper, lower):
    """実際のCompose解決結果から非公開の2変数だけを照合する。"""
    environment = model["services"]["influx-explorer"]["environment"]
    if environment.get("NO_PROXY") != f"{upper},{BYPASS}":
        raise ValueError("EXPLORER_NO_PROXY_UPPER_MISMATCH")
    if environment.get("no_proxy") != f"{lower},{BYPASS}":
        raise ValueError("EXPLORER_NO_PROXY_LOWER_MISMATCH")


class ProtectedExplorer:
    """Basic認証はループバックゲートにだけ送信。リダイレクトを拒否。"""

    def __init__(self, directory):
        account = json.loads((directory / "operator.json").read_text())
        raw = (account["user"] + ":" + account["password"]).encode()
        self.auth = "Basic " + base64.b64encode(raw).decode()
        self.http = build_opener(
            ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(CookieJar())
        )

    def request(self, path, method="GET", body=None, *, authenticated=True):
        """固定パスだけを開き、応答の本文や認証情報を出力しない。"""
        if not path.startswith("/api/") or path.startswith("//"):
            raise ValueError("EXPLORER_ROUTE_MUST_BE_LOCAL_API")
        headers = {"Accept": "application/json", "Origin": ORIGIN}
        if authenticated:
            headers["Authorization"] = self.auth
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = Request(ORIGIN + path, data=data, headers=headers, method=method)
        try:
            with self.http.open(req, timeout=10) as response:
                return response.status, response.read(2**20)
        except HTTPError as error:
            # エラー本文にはアプリが認証入力を含める可能性がある。
            return error.code, b""

    def json(self, path, method="GET", body=None):
        """通常処理のHTTPステータスとJSON構造を検証する。"""
        status, raw = self.request(path, method, body)
        if status not in {200, 201, 204}:
            raise ValueError(f"EXPLORER_API_STATUS_{status}")
        return json.loads(raw) if raw else None

    def ready(self):
        """通常の健康APIを、認証付き入口経由で一定時間だけ待つ。"""
        for _ in range(20):
            try:
                status, _ = self.request("/api/health")
                if status == 200:
                    return
            except (URLError, TimeoutError):
                pass
            time.sleep(1)
        raise ValueError("EXPLORER_NOT_READY")

    def require_basic_auth(self):
        """登録・選択・SQL・healthに認証なしでは入れないことを確認。"""
        paths = (
            ("/api/health", "GET"),
            (SERVERS, "GET"),
            (SERVERS, "POST"),
            (f"{SERVERS}/active", "GET"),
            (f"{SERVERS}/fixture", "PATCH"),
            (QUERY, "POST"),
        )
        for path, method in paths:
            status, _ = self.request(path, method, authenticated=False)
            if status != 401:
                raise ValueError("EXPLORER_BASIC_AUTH_NOT_ENFORCED")


def retained(explorer, identifier):
    """登録された同じサーバーと選択状態が残っているか照合。"""
    records = explorer.json(SERVERS)
    matching = [record for record in records if record["name"] == SERVER]
    if len(matching) != 1:
        raise ValueError("EXPLORER_REGISTRATION_NOT_UNIQUE")
    record = matching[0]
    if str(record.get("id")) != identifier:
        raise ValueError("EXPLORER_REGISTERED_ID_MISMATCH")
    # URLの空パスとルートパスは同じ接続先。ほかの差異は許容しない。
    if record.get("influxServer") not in (CORE, f"{CORE}/"):
        raise ValueError("EXPLORER_REGISTERED_ORIGIN_MISMATCH")
    active = explorer.json(f"{SERVERS}/active")
    if not isinstance(active, dict) or active.get("id") is None:
        raise ValueError("EXPLORER_ACTIVE_ID_MISSING")
    if str(active["id"]) != identifier:
        raise ValueError("EXPLORER_ACTIVE_ID_MISMATCH")


def verify_sql(explorer):
    """固定DBを選択した公開APIで、順序を含む3行だけを照合。"""
    result = explorer.json(
        QUERY,
        "POST",
        {
            "database": DATABASE,
            "queryLanguage": "sql",
            "query": SQL,
            "workspaceId": "isolated-explorer",
            "isSaveHistory": False,
        },
    )
    rows = result["data"]
    if [row["celsius"] for row in rows] != [24.5, 23.5, 22.5]:
        raise ValueError("EXPLORER_SQL_ROWS_MISMATCH")


def verify(directory, model):
    """通常登録と再起動後の読取を、同じ公開ゲートから確認する。"""

    def proxy_count():
        return compose(
            *model,
            "exec",
            "-T",
            "probe-proxy",
            "python",
            "/probe.py",
            "count-explorer",
        )

    def container_health(*extra):
        return compose(
            *model,
            "exec",
            "-T",
            "influx-explorer",
            "curl",
            "--silent",
            "--max-time",
            "5",
            "--output",
            "/dev/null",
            "--write-out",
            "%{http_code}",
            *extra,
            UI_HEALTH,
        )

    stage = "proxy-and-health"
    try:
        model_data = json.loads(compose(*model, "config", "--format", "json"))
        check_model(model_data, UPPER, LOWER)
        explorer = ProtectedExplorer(directory)
        explorer.ready()
        explorer.require_basic_auth()
        if proxy_count() != "0" or container_health() != "200":
            raise ValueError("EXPLORER_DIRECT_HEALTH_FAILED")
        if proxy_count() != "0":
            raise ValueError("EXPLORER_DIRECT_HEALTH_USED_PROXY")
        stage = "protected-server-registration"
        token = json.loads((directory / "influx-admin.json").read_text())[
            "token"
        ]
        if not token.startswith("apiv3_"):
            raise ValueError("FIXTURE_TOKEN_FORMAT")
        created = explorer.json(
            SERVERS,
            "POST",
            {
                "name": SERVER,
                "influxServer": CORE,
                "apiToken": token,
                "databaseNames": [DATABASE],
            },
        )
        identifier = str(created["id"])
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", identifier):
            raise ValueError("EXPLORER_SERVER_ID_INVALID")
        explorer.json(f"{SERVERS}/{identifier}", "PATCH", {"isActive": True})
        retained(explorer, identifier)
        stage = "three-synthetic-sql-rows"
        verify_sql(explorer)
        stage = "restart-and-read-without-reregistering"
        compose(*model, "restart", "--timeout", "10", "influx-explorer")
        explorer.ready()
        explorer.require_basic_auth()
        retained(explorer, identifier)
        verify_sql(explorer)
        stage = "proxy-negative-and-positive-controls"
        if proxy_count() != "0":
            raise ValueError("EXPLORER_BACKEND_USED_PROXY")
        if container_health("--noproxy", "") != "502" or proxy_count() != "1":
            raise ValueError("EXPLORER_PROXY_POSITIVE_CONTROL_FAILED")
        print("Explorer認証・直接200・SQL3行・再起動・プロキシ対照を確認。")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        detail = str(error)
        public = re.fullmatch(r"EXPLORER_[A-Z0-9_]{1,80}", detail)
        reason = detail if public else type(error).__name__
        raise SystemExit(
            f"EXPLORER_ACCEPTANCE_FAILED_STAGE={stage} REASON={reason}"
        ) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("model", nargs="+")
    args = parser.parse_args()
    project = (
        args.model[args.model.index("-p") + 1] if "-p" in args.model else ""
    )
    temporary = Path(os.environ.get("RUNNER_TEMP") or "").resolve()
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.environ.get("RUNNER_OS") != "Linux"
        or os.environ.get("RUNNER_ARCH") != "X64"
        or os.environ.get("GITHUB_REPOSITORY", "").lower()
        != "hiromura16/lakehouse-foundation-r"
        or project != "native-ci"
        or args.directory.resolve() != temporary / "native-tools"
    ):
        parser.error("EXPLORER_ACCEPTANCE_HOSTED_NATIVE_CI_ONLY")
    verify(args.directory, args.model)


if __name__ == "__main__":
    main()
