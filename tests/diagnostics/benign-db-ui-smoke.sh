#!/usr/bin/env bash
# Exact sources and local, throwaway volumes only. Never deploy or publish.
set -Eeuo pipefail
umask 077

if [[ "${DB_UI_CLEAN_ENV:-}" != 1 ]]; then
  exec env -i DB_UI_CLEAN_ENV=1 PATH="$PATH" LANG=C.UTF-8 \
    RUNNER_TEMP="${RUNNER_TEMP:-}" GITHUB_ACTIONS="${GITHUB_ACTIONS:-}" \
    GITHUB_REPOSITORY="${GITHUB_REPOSITORY:-}" RUNNER_OS="${RUNNER_OS:-}" \
    RUNNER_ARCH="${RUNNER_ARCH:-}" RUNNER_ENVIRONMENT="${RUNNER_ENVIRONMENT:-}" \
    GITHUB_EVENT_NAME="${GITHUB_EVENT_NAME:-}" GITHUB_BASE_REF="${GITHUB_BASE_REF:-}" \
    bash "$0" "$@"
fi

head=394ad621ed464854569ab26f21791ca7c5358722
repository="${GITHUB_REPOSITORY:-}"
mode="${1:-}"
if [[ "$mode" != --prepare-only && ( $# != 0 ||
  "${GITHUB_ACTIONS:-}" != true ||
  "${RUNNER_ENVIRONMENT:-}" != github-hosted || "${RUNNER_OS:-}" != Linux ||
  "${RUNNER_ARCH:-}" != X64 || "${GITHUB_EVENT_NAME:-}" != pull_request ||
  "${GITHUB_BASE_REF:-}" != main ||
  "${repository,,}" != hiromura16/lakehouse-foundation-r ||
  "$(uname -m)" != x86_64 ) ]]; then
  echo 'DB_UI_SMOKE_HOSTED_AMD64_ONLY' >&2
  exit 2
fi
test "$(git rev-parse HEAD)" = "$head"
test -z "$(git status --porcelain --untracked-files=all)"
stage=initialize
scratch=$(mktemp -d "${RUNNER_TEMP:?}/db-ui-smoke.XXXXXXXX")
controls=()
live=0
cleanup() {
  local status=$1
  if (( live )); then
    "${controls[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  fi
  rm -rf -- "$scratch"
  if (( status )); then
    printf 'DB_UI_SMOKE_FAILED_STAGE=%s\n' "$stage" >&2
  fi
}
trap 'cleanup "$?"' EXIT
export HOME="$scratch" TMPDIR="$scratch"
export COMPOSE_DISABLE_ENV_FILE=1
site="$scratch/site.env"
tools="$scratch/tools"
stage=prepare-generated-fixtures
python3 native/setup.py --output "$site" --landing "$scratch/landing" >/dev/null 2>&1
python3 native/tools/setup.py --directory "$tools" >/dev/null 2>&1
printf 'LAKEHOUSE_OPS_HTPASSWD=%s\n' "$tools/operator.htpasswd" >> "$site"
cat > "$scratch/no-egress.yaml" <<'YAML'
networks:
  tools_apps:
    internal: true
YAML
stamp=${scratch##*.}
controls=(docker --context default compose --project-name "db-ui-smoke-${stamp,,}"
  --env-file "$site" --env-file "$tools/tools.env"
  -f compose.yaml -f compose.gui.yaml -f compose.tools.yaml
  -f "$scratch/no-egress.yaml")
stage=assert-exact-model
"${controls[@]}" config --format json > "$scratch/config.json" 2>/dev/null
python3 - "$scratch/config.json" <<'PY'
import json
import sys
from pathlib import Path

config = json.loads(Path(sys.argv[1]).read_text())
pg_ref = (
    "postgres:18.7-alpine3.24@sha256:"
    "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71"
)
ui_ref = (
    "docker.io/influxdata/influxdb3-ui:1.12.0@sha256:"
    "01a29e2e547574dbd112412af0ea81992f05457b0ce887d30453606b864d20e4"
)
targets = {
    "catalog-db": (pg_ref, "catalog_db"),
    "tools-db": (pg_ref, "automation_db"),
    "influx-explorer": (ui_ref, "tools_apps"),
}
for name, (ref, net) in targets.items():
    svc = config["services"][name]
    assert svc["image"] == ref
    assert set(svc["networks"]) == {net}
    assert config["networks"][net]["internal"] is True
    assert not svc.get("ports") and not svc.get("privileged")
    assert not svc.get("cap_add") and not svc.get("network_mode")
    assert all(v["type"] == "volume" for v in svc.get("volumes", []))
assert config["services"]["influx-explorer"]["command"] == ["--mode=query"]
PY
if [[ "$mode" == --prepare-only ]]; then
  echo 'DB_UI_SMOKE_DECLARE_ONLY: exact synthetic Compose config passed'
  trap - EXIT
  cleanup 0
  exit 0
fi

# Child tools only receive known public CI context; the smoke uses no credentials
# beyond locally generated database/app fixture values.
export DOCKER_CONFIG="$scratch/docker"
mkdir "$DOCKER_CONFIG"
unset DOCKER_CONTEXT
export DOCKER_HOST=unix:///var/run/docker.sock
stage=pull-public-pins
"${controls[@]}" pull catalog-db tools-db influx-explorer >/dev/null 2>&1
live=1
stage=initialize-both-pg-data-volumes
"${controls[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 90 \
  catalog-db tools-db >/dev/null 2>&1
for role in catalog-db tools-db; do
  stage="initialize-$role"
  # Expand fixture-only values inside the container, not on the host.
  # shellcheck disable=SC2016
  "${controls[@]}" exec -T "$role" sh -ec '
    psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"
  ' <<'SQL' > "$scratch/db-check" 2>/dev/null
CREATE TABLE smoke_test_only (marker text NOT NULL);
INSERT INTO smoke_test_only VALUES ('synthetic-restart-proof');
SHOW server_version_num;
SQL
  grep -Fxq '180007' "$scratch/db-check"
  stage="restart-$role-on-existing-volume"
  "${controls[@]}" stop --timeout 30 "$role" >/dev/null 2>&1
  "${controls[@]}" up -d --no-deps --no-build --pull never --force-recreate \
    --wait --wait-timeout 90 "$role" >/dev/null 2>&1
  # Expand fixture-only values inside the container, not on the host.
  # shellcheck disable=SC2016
  "${controls[@]}" exec -T "$role" sh -ec '
    psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"
  ' <<'SQL' > "$scratch/db-check" 2>/dev/null
SELECT marker FROM smoke_test_only;
SQL
  grep -Fxq 'synthetic-restart-proof' "$scratch/db-check"
  printf 'PG_INIT_AND_EXISTING_VOLUME_RESTART_OK=%s\n' "$role"
done

stage=normal-explorer-query-mode-homepage
"${controls[@]}" up -d --no-deps --no-build --pull never \
  influx-explorer >/dev/null 2>&1
for _attempt in {1..40}; do
  if "${controls[@]}" exec -T influx-explorer curl --noproxy '*' --fail \
    --silent --max-time 4 http://127.0.0.1:8080/ > "$scratch/html" 2>/dev/null &&
    grep -Eiq '<!doctype html>|<html' "$scratch/html"; then
    echo 'INFLUX_EXPLORER_QUERY_MODE_HOMEPAGE_OK'
    trap - EXIT
    cleanup 0
    exit 0
  fi
  sleep 2
done
exit 1
