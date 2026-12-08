#!/usr/bin/env bash
# 一時CAとループバックのみを使い、読み取りの一貫性を実SQL Serverで照合する。
set -Eeuo pipefail

dock=(docker)
if [[ "${1:-}" == --sudo ]]; then
  dock=(sudo -n docker)
  shift
fi
mode=source
if [[ "${1:-}" == --cdc-contract ]]; then
  mode=cdc-contract
  shift
elif [[ "${1:-}" == --cdc-infrastructure ]]; then
  mode=cdc-infrastructure
  shift
fi
if [[ "$mode" == cdc-contract || "$mode" == cdc-infrastructure ]]; then
  cdc_infra_repository="${GITHUB_REPOSITORY:-}"
  if [[ ${#dock[@]} != 1 || "${GITHUB_ACTIONS:-}" != true ||
    "${RUNNER_ENVIRONMENT:-}" != github-hosted || "${RUNNER_OS:-}" != Linux ||
    "${cdc_infra_repository,,}" != hiromura16/lakehouse-foundation-r ]]; then
    printf '%s\n' 'CDC_INFRA_HOSTED_ONLY' >&2
    exit 1
  fi
fi
check_python="${1:?pymssqlを導入済みのPython実行ファイルを指定してください}"
fixture=tests/integration/sqlserver
image=mcr.microsoft.com/mssql/server@sha256:05644dad1266ca3d445d1e8f6d2ebb9a6a03df9a39376e0f7b48917356dca9d9
if [[ "$mode" == cdc-contract || "$mode" == cdc-infrastructure ]]; then
  # 起動と所有権照合で、同じSQL Server 2022の固定参照を使う。
  image=$("$check_python" -c 'from tests.integration.sqlserver.cdc_infrastructure_evidence import SQL_FIXTURE_IMAGE; print(SQL_FIXTURE_IMAGE)')
fi
umask 077
stage=$(mktemp -d)
stage=$(cd -- "$stage" && pwd -P)
site="foundation-r-sqlserver-$(openssl rand -hex 8)"
certs="$site-tls"

cleanup() {
  local status=$?
  trap - EXIT
  if "${dock[@]}" inspect --type container "$site" >/dev/null 2>&1; then
    if ((status)); then
      # コンテナ環境変数に入れた合成パスワードをログに展開しない。
      "${dock[@]}" inspect --format '{{.State.Status}} {{.State.ExitCode}}' "$site" >&2 || true
    fi
    "${dock[@]}" rm -f -v "$site" >/dev/null || status=1
  fi
  if "${dock[@]}" volume inspect "$certs" >/dev/null 2>&1; then
    "${dock[@]}" volume rm "$certs" >/dev/null || status=1
  fi
  rm -rf -- "$stage" || status=1
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

tls_mode=verified
if [[ "$mode" == cdc-infrastructure ]]; then
  tls_mode="${CDC_INFRA_FIXTURE_TLS:-verified}"
  scope="${CDC_INFRA_FIXTURE_SCOPE:-full}"
  case "$scope:$tls_mode" in
    smoke:poc|full:verified|full:poc|table-selection:poc|table-selection:verified|namespace:poc) ;;
    *) echo 'CDC_INFRA_BAD_SCOPE' >&2; exit 1 ;;
  esac
fi
case "$tls_mode" in
  poc)
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
      -addext subjectAltName=DNS:localhost -addext extendedKeyUsage=serverAuth \
      -keyout "$stage/server-key.pem" -out "$stage/server.pem" 2>/dev/null
    # 合成SQLを初期化するlocalhostクライアントだけが一時証明書を信頼する。
    cp -- "$stage/server.pem" "$stage/ca.pem"
    ;;
  verified)
    for ca in ca wrong-ca; do
      openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
        -subj "/CN=Foundation R SQL fixture $ca" \
        -addext basicConstraints=critical,CA:TRUE \
        -addext keyUsage=critical,keyCertSign,cRLSign \
        -keyout "$stage/$ca-key.pem" -out "$stage/$ca.pem" 2>/dev/null
    done
    openssl req -newkey rsa:2048 -nodes -subj /CN=localhost \
      -keyout "$stage/server-key.pem" -out "$stage/server.csr" 2>/dev/null
    printf '%s\n' 'subjectAltName=DNS:localhost' 'extendedKeyUsage=serverAuth' \
      > "$stage/extensions"
    openssl x509 -req -in "$stage/server.csr" -CA "$stage/ca.pem" \
      -CAkey "$stage/ca-key.pem" -CAcreateserial -days 1 \
      -extfile "$stage/extensions" -out "$stage/server.pem" 2>/dev/null

    ;;
  *) exit 1 ;;
esac

{
  printf 'MSSQL_SA_PASSWORD=Aa9!%s\n' "$(openssl rand -hex 24)"
  printf 'MSSQL_PID=Developer\nMSSQL_MEMORY_LIMIT_MB=2048\n'
  if [[ "$mode" == cdc-contract || "$mode" == cdc-infrastructure ]]; then
    printf 'MSSQL_AGENT_ENABLED=true\n'
  fi
} > "$stage/fixture.env"
cat > "$stage/mssql.conf" <<'CONFIG'
[network]
forceencryption = 1
tlscert = /fixture-tls/server.pem
tlskey = /fixture-tls/server-key.pem
CONFIG
if [[ "$mode" == cdc-contract || "$mode" == cdc-infrastructure ]]; then
  printf '\n[sqlagent]\nenabled = true\n' >> "$stage/mssql.conf"
fi
chmod 0444 "$stage/mssql.conf"
"${dock[@]}" pull "$image" >/dev/null
"${dock[@]}" volume create "$certs" >/dev/null
"${dock[@]}" run --rm --pull never --network none --user 0 --entrypoint /bin/sh \
  --mount "type=bind,src=$stage/server-key.pem,dst=/incoming.key,readonly" \
  --mount "type=bind,src=$stage/server.pem,dst=/incoming.pem,readonly" \
  --mount "type=volume,src=$certs,dst=/fixture-tls" "$image" -ec \
  'install -m 0400 -o mssql /incoming.key /fixture-tls/server-key.pem
   install -m 0400 -o mssql /incoming.pem /fixture-tls/server.pem'

# MicrosoftのDeveloper版を閉じた合成試験に使う。通常の配備には含めない。
fixture_labels=()
if [[ "$mode" == cdc-contract || "$mode" == cdc-infrastructure ]]; then
  fixture_labels+=(--label "io.foundation-r.cdc-infrastructure.sql-fixture=$site")
fi
"${dock[@]}" run -d --pull never --init --name "$site" "${fixture_labels[@]}" \
  --publish 127.0.0.1::1433 --memory 3g --cpus 2 \
  --env-file "$stage/fixture.env" --env ACCEPT_EULA=Y \
  --mount "type=bind,src=$stage/mssql.conf,dst=/var/opt/mssql/mssql.conf,readonly" \
  --mount "type=volume,src=$certs,dst=/fixture-tls,readonly" "$image" >/dev/null

binding=$("${dock[@]}" port "$site" 1433)
if [[ ! "$binding" =~ ^127\.0\.0\.1:([1-9][0-9]*)$ ]]; then
  printf '%s\n' '合成SQL Serverのループバックポートを確認できません。' >&2
  exit 1
fi
if [[ "$mode" == cdc-infrastructure ]]; then
  entry=cdc_infrastructure_acceptance.py
  extra=("$scope")
  case "$scope" in
    table-selection) entry=cdc_table_selection_acceptance.py; extra=() ;;
    namespace) entry=cdc_table_selection_acceptance.py ;;
  esac
  env -i PATH="$PATH" HOME="$stage" \
    GITHUB_ACTIONS="$GITHUB_ACTIONS" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \
    RUNNER_OS="$RUNNER_OS" GITHUB_REPOSITORY="$GITHUB_REPOSITORY" \
    GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_EVENT_PATH="$GITHUB_EVENT_PATH" \
    GITHUB_REF="$GITHUB_REF" GITHUB_WORKFLOW_REF="$GITHUB_WORKFLOW_REF" \
    CDC_INFRA_ARCHIVES_DIR="${CDC_INFRA_ARCHIVES_DIR:?CDC_INFRA_ARCHIVES_REQUIRED}" \
    "$check_python" "$fixture/$entry" \
    "$stage" "${BASH_REMATCH[1]}" "$site" "$tls_mode" "${extra[@]}"
  exit 0
fi
entry=acceptance.py
if [[ "$mode" == cdc-contract ]]; then
  env -i PATH="$PATH" HOME="$stage" \
    GITHUB_ACTIONS="$GITHUB_ACTIONS" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \
    RUNNER_OS="$RUNNER_OS" GITHUB_REPOSITORY="$GITHUB_REPOSITORY" \
    GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_EVENT_PATH="$GITHUB_EVENT_PATH" \
    GITHUB_REF="$GITHUB_REF" GITHUB_WORKFLOW_REF="$GITHUB_WORKFLOW_REF" \
    "$check_python" "$fixture/cdc_contract_acceptance.py" \
    "$stage" "${BASH_REMATCH[1]}" "$site"
  exit 0
fi
env -i PATH="$PATH" HOME="$stage" \
  "$check_python" "$fixture/$entry" "$stage" "${BASH_REMATCH[1]}"
