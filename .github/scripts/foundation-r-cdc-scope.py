"""同一コミットの差分から、隔離したCDC実行が必要か判定する。"""

import os
import re
import subprocess
from fnmatch import fnmatchcase

CDC_PATHS = (
    ".github/actions/setup-pinned-uv/*",
    ".github/scripts/foundation-r-cdc-scope.py",
    ".github/workflows/cdc-infrastructure.yml",
    ".github/workflows/generic-cdc-e2e.yml",
    ".github/workflows/validate.yml",
    ".dockerignore",
    "compose.yaml",
    "compose.cdc.infrastructure*.yaml",
    "contracts/native/data-products.json",
    "deploy/operations/compose.cdc-control-pgadmin.yaml",
    "deploy/sources/compose.cdc.yaml",
    "infra/cdc/*",
    "infra/cdc-infrastructure/*",
    "infra/cdc_control/*",
    "infra/proxy/install_ca.py",
    "infra/proxy/uv_sync.py",
    "medallion/*",
    "native/Dockerfile",
    "native/edge/*",
    "native/openapi.json",
    "native/requirements*.lock",
    "native/*.py",
    "requirements-dev.lock",
    "scripts/cdc_*.py",
    "scripts/landing_contract.py",
    "scripts/raw_file_input.py",
    "scripts/sql_batch_worker.py",
    "setup/cdc_setup.py",
    "setup/initialize_platform.py",
    "tests/integration/generic_cdc/*",
    "tests/integration/sqlserver/cdc_*",
    "tests/integration/sqlserver/verify-kafka-apk.sh",
    "tests/test_cdc_*.py",
    "tools/quality/*",
)
SHA = re.compile(r"[0-9a-f]{40}")


def affected(paths):
    """共有入力を含む差分だけCDCのライブ試験を起動する。"""
    return any(
        fnmatchcase(path, pattern) for path in paths for pattern in CDC_PATHS
    )


def cdc_scope(env, get_diff=subprocess.check_output):
    """確実な差分を取得できないときは、既定でCDCを検証する。"""
    if env.get("CDC_REPOSITORY") != "hiromura16/lakehouse-foundation-R":
        return False
    event = env.get("CDC_EVENT")
    if event == "workflow_dispatch":
        return env.get("CDC_MANUAL") == "true"
    if (
        event != "pull_request"
        or env.get("CDC_HEAD_REPOSITORY") != env.get("CDC_REPOSITORY")
        or env.get("CDC_BASE") not in ("main", "codex/generic-cdc-pg-iceberg")
    ):
        return False

    before = env.get("CDC_BEFORE", "")
    head = env.get("CDC_HEAD", "")
    if not SHA.fullmatch(before) or not SHA.fullmatch(head):
        return True
    try:
        data = get_diff(
            [
                "git",
                "diff",
                "--no-renames",
                "--name-only",
                "-z",
                before,
                head,
                "--",
            ],
            timeout=30,
            stderr=subprocess.DEVNULL,
        )
        return affected(data.decode("utf-8").split("\0"))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return True


if __name__ == "__main__":
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        value = "true" if cdc_scope(os.environ) else "false"
        print(f"cdc={value}", file=output)
