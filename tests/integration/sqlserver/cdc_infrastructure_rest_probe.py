"""Hosted 合成試験だけで実際のConnector REST境界を検査する。"""

import json
import re
import sys
from pathlib import Path

if __package__:
    from .cdc_infrastructure_secret_gate import (
        SecretAudit,
        SyntheticSecretFound,
    )
else:
    from cdc_infrastructure_secret_gate import (
        SecretAudit,
        SyntheticSecretFound,
    )

PREFIX = "CDC_INFRA_REST_PROBE="
FIELDS = (
    "rest_request_match",
    "rest_response_match",
    "subprocess_argument_match",
    "environment_match",
    "stdout_match",
    "stderr_match",
)
METHODS = ("GET", "POST")


def rest_route(
    args,
    service,
    connector,
    data,
    *,
    listener="http://127.0.0.1:8083",
    container=None,
    allow_put=False,
):
    """実CLIの固定サービス・ループバック・Connector経路だけ認識する。"""
    path = next(
        (
            item.removeprefix(listener)
            for item in args
            if isinstance(item, str) and item.startswith(listener + "/")
        ),
        None,
    )
    if path is None:
        if "curl" in args:
            raise SyntheticSecretFound("SYNTHETIC_REST_UNEXPECTED_LISTENER")
        return None
    if args.count("curl") != 1:
        raise SyntheticSecretFound("SYNTHETIC_REST_UNEXPECTED_COMMAND")
    curl = args.index("curl")
    invocation = (
        ["exec", "-T", service]
        if container is None
        else ["exec", *(["-i"] if data is not None else []), container]
    )
    start = curl - len(invocation)
    if args[start:curl] != invocation:
        raise SyntheticSecretFound("SYNTHETIC_REST_UNEXPECTED_SERVICE")
    if path in {"/", "/connector-plugins"} and data is None:
        return None
    if path not in {
        "/connectors",
        f"/connectors/{connector}/config",
        f"/connectors/{connector}/status",
        f"/connectors/{connector}/offsets",
    }:
        raise SyntheticSecretFound("SYNTHETIC_REST_UNEXPECTED_ROUTE")
    post = args[-6:] == [
        "-X",
        "POST",
        "-H",
        "Content-Type: application/json",
        "--data-binary",
        "@-",
    ]
    if post and path == "/connectors" and isinstance(data, str) and data:
        return "POST"
    if (
        allow_put
        and path == f"/connectors/{connector}/config"
        and args[-6:]
        == [
            "-X",
            "PUT",
            "-H",
            "Content-Type: application/json",
            "--data-binary",
            "@-",
        ]
        and isinstance(data, str)
        and data
    ):
        return "PUT"
    if not post and data is None and "-X" not in args:
        return "GET"
    raise SyntheticSecretFound("SYNTHETIC_REST_UNEXPECTED_METHOD")


def observe_call(call, audit, counts, service, connector, **route_options):
    """本体の call と実際の副作用・応答を維持し、比較だけ追加する。"""

    def checked(args, environment, *, data=None, raw=False):
        """応答の解析・親への出力より前に比較する。"""
        audit.inspect("subprocess_argument_match", args, "connect")
        audit.inspect("environment_match", environment, "connect")
        method = rest_route(
            list(args), service, connector, data, **route_options
        )
        if method:
            audit.inspect("rest_request_match", args, "connect")
            audit.inspect("rest_request_match", data or b"", "connect")
            counts[method]["request"] += 1
        result = call(args, environment, data=data, raw=raw)
        code, output, errors = result
        audit.inspect("stderr_match", errors, "connect")
        if method and not code and isinstance(output, str):
            body, separator, status = output.rpartition("\n")
            if separator and re.fullmatch("[1-5][0-9][0-9]", status):
                audit.inspect("rest_response_match", body, "connect")
                counts[method]["response"] += 1
        audit.inspect("stdout_match", output, "connect")
        return result

    return checked


def main(*, allow_put=False):
    """固定診断と合成観測値の数だけを親ハーネスへ返す。"""
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    import cdc_infrastructure as production  # noqa: PLC0415

    if not production.hosted_fixture(production.os.environ):
        return 2
    methods = (*METHODS, "PUT") if allow_put else METHODS
    counts = {verb: {"request": 0, "response": 0} for verb in methods}
    try:
        data = json.loads(sys.stdin.buffer.read(1024))
        audit = SecretAudit(data["reader"], data["writer"], data["trust"])
        connector = data.get("connector", production.CONNECTOR)
        listener = data.get(
            "listener", production.LEGACY_NAMESPACE.connect_listener
        )
        container = data.get("connect_container")
        if (
            not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", connector)
            or not re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]{1,5}", listener)
            or (container and not re.fullmatch(r"[a-f0-9]{64}", container))
        ):
            return 2
    except (ValueError, KeyError, TypeError):
        return 2
    production.call = observe_call(
        production.call,
        audit,
        counts,
        production.CONNECT,
        connector,
        listener=listener,
        container=container,
        allow_put=allow_put,
    )
    status = 2
    try:
        status = production.main()
    finally:
        # main() は ValueError をサニタイズして捕捉するため、照合の一致は
        # exit codeだけでなく固定キーでも伝える。
        print(
            PREFIX
            + json.dumps(
                {
                    "observed": {key: audit.observed[key] for key in FIELDS},
                    "matches": {key: audit.matches[key] for key in FIELDS},
                    "methods": counts,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
    return status


if __name__ == "__main__":
    raise SystemExit(main())
