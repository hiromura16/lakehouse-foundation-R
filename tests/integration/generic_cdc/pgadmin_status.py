"""隔離pgAdminの失敗診断は既定の分類だけを返す。"""

import argparse
import re
import sys


def classify_startup(text: str) -> str:
    """ログ本文を開示せず既知の起動失敗に分類する。"""
    checks = (
        (
            "LOGIN_EMAIL_REJECTED",
            (
                "does not appear to be a valid email address",
                "a special-use or reserved name",
            ),
        ),
        (
            "PASSWORD_FILE_UNREADABLE",
            (
                "pgadmin_default_password_file",
                "the file does not exist or is not readable",
            ),
        ),
        (
            "TLS_CONFIGURATION",
            (
                "server.cert",
                "server.key",
                "private key does not match",
            ),
        ),
        (
            "BIND_CONFLICT",
            ("address already in use", "port is already allocated"),
        ),
        (
            "PERMISSION_DENIED",
            ("permission denied", "operation not permitted"),
        ),
    )
    lowered = text.lower()
    return next(
        (
            name
            for name, clues in checks
            if any(clue in lowered for clue in clues)
        ),
        "UNDETERMINED",
    )


def binding_result(text: str) -> str:
    """ブラウザーへ渡す前に唯一の固定IPv4ループバック割当かを確認。"""
    lines = text.splitlines()
    if not lines or text in ("", "\n"):
        return "MISSING"
    if len(lines) != 1:
        return "AMBIGUOUS"
    found = re.fullmatch(r"127[.]0[.]0[.]1:([0-9]{1,5})", lines[0])
    if found is None:
        return "NON_LOOPBACK_OR_INVALID"
    if not 1024 <= int(found[1]) <= 65535:
        return "PORT_OUT_OF_RANGE"
    return "LOOPBACK_VERIFIED"


def ready_binding(text: str) -> str:
    """製品中継からの正確な1行以外をブラウザーの入口に使わない。"""
    match = re.fullmatch(r"CDC_PGADMIN_LOOPBACK_READY=([^\r\n]+)\n", text)
    if not match or binding_result(match[1]) != "LOOPBACK_VERIFIED":
        raise ValueError("FIXTURE_PGADMIN_ROUTE_READY_UNVERIFIED")
    return match[1]


_ROUTE_CODES = frozenset(
    {
        "COMPOSE_PROJECT_INVALID",
        "DOCKER_EVIDENCE_CANCELLED",
        "DOCKER_EVIDENCE_INVALID",
        "DOCKER_EVIDENCE_UNAVAILABLE",
        "LOCAL_BIND_PORT_INVALID",
        "LOCAL_LIFETIME_INVALID",
        "LOCAL_LINUX_DOCKER_REQUIRED",
        "LOCAL_RELAY_FAILED",
        "PGADMIN_ADDRESS_BOUNDARY",
        "PGADMIN_CONTAINER_AMBIGUOUS",
        "PGADMIN_CONTAINER_BOUNDARY",
        "PGADMIN_NETWORK_BOUNDARY",
        "PGADMIN_PEER_CHANGED",
        "PGADMIN_TLS_UNVERIFIED",
        "PGADMIN_TLS_CERT_FILE_UNVERIFIED",
        "PGADMIN_TLS_CERT_UNVERIFIED",
        "PGADMIN_TLS_LISTENER_NOT_READY",
        "PGADMIN_HOST_ROUTE_UNREACHABLE",
        "PGADMIN_TCP_CONNECT_FAILED",
    }
)


def route_result(text: str) -> str:
    """定型の停止コード1個だけを選び、他の本文は破棄する。"""
    match = re.fullmatch(r"CDC_PGADMIN_LOOPBACK_STOP=([A-Z_]+)\n", text)
    if match and match[1] in _ROUTE_CODES:
        return match[1]
    return "NO_APPROVED_STOP_CODE"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("startup", "port", "route", "ready"))
    args = parser.parse_args()
    content = sys.stdin.read(65537)
    if len(content) > 65536:
        print("GENERIC_CDC_PGADMIN_PROBE_INPUT_TOO_LARGE")
        return 1
    if args.stage == "startup":
        print(
            f"GENERIC_CDC_PGADMIN_START_DIAGNOSTIC={classify_startup(content)}"
        )
        return 0
    if args.stage == "route":
        print(f"GENERIC_CDC_PGADMIN_ROUTE_STOP={route_result(content)}")
        return 0
    if args.stage == "ready":
        try:
            print(ready_binding(content))
        except ValueError:
            print(
                "GENERIC_CDC_PGADMIN_ROUTE_READY_UNVERIFIED", file=sys.stderr
            )
            return 1
        return 0
    result = binding_result(content)
    print(f"GENERIC_CDC_PGADMIN_PORT={result}")
    return 0 if result == "LOOPBACK_VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
