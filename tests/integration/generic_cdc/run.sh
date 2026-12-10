#!/usr/bin/env bash
# 使い捨て合成サービスだけでCDCの前半を実証する。set -xは禁止。
set -Eeuo pipefail
umask 077
# 詳細診断は必須のHostedジョブから呼ばない。明示実行でも別の検証済み
# 診断用イメージ証跡を要求し、既存の使い捨てランナー境界は維持する。
diagnostics_requested=0
case "${#}:${1:-}" in
    0:) ;;
    1:--diagnostics) diagnostics_requested=1 ;;
    *) echo 'GENERIC_CDC_INVALID_FIXTURE_ARGUMENTS' >&2; exit 1 ;;
esac
root=$(git rev-parse --show-toplevel)
cd "$root"
suite=tests/integration/generic_cdc
export GENERIC_CDC_QUERY_SCRIPT_DIR="$root/$suite"
repository=${GITHUB_REPOSITORY:-}
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ||
  "${RUNNER_OS:-}" != Linux || "${repository,,}" != hiromura16/lakehouse-foundation-r ||
  "$(uname -m)" != x86_64 ]]; then
    echo 'GENERIC_CDC_HOSTED_AMD64_ONLY' >&2
    exit 1
fi
if [[ -v DOCKER_HOST || -v DOCKER_CONTEXT ]]; then
    echo 'GENERIC_CDC_NO_EXTERNAL_DOCKER' >&2
    exit 1
fi
# Kafkaだけは同じrunnerの検査済みアーカイブから起動する。
archive="${CDC_INFRA_ARCHIVES_DIR:?verified Kafka OCI directory required}/kafka.json"
config=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["config"])' "$archive")
manifest=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifest"])' "$archive")
tag=$(python3 scripts/cdc_infrastructure_images.py local-tag kafka ci --config "$config")
python3 scripts/cdc_infrastructure_images.py inspect-local "$tag" --manifest "$manifest"
export GENERIC_CDC_KAFKA_IMAGE="$tag"
assignments=$(python3 "$suite/hosted_stage.py" create)
while IFS='=' read -r name value; do
    case "$name" in GENERIC_CDC_PROJECT|GENERIC_CDC_STAGE|GENERIC_CDC_NAMESPACE|GENERIC_CDC_TOPIC_PREFIX|GENERIC_CDC_TRINO_CATALOG_DIR)
        export "$name=$value" ;;
    *) exit 1 ;;
    esac
done <<< "$assignments"
stage="${GENERIC_CDC_STAGE:?}"
project="${GENERIC_CDC_PROJECT:?}"
export COMPOSE_PROJECT_NAME="$project"
ns="${GENERIC_CDC_NAMESPACE:?}"
prefix="${GENERIC_CDC_TOPIC_PREFIX:?}"
python3 setup/initialize_platform.py --output "$stage/site.env" --landing "$stage/landing"
python3 "$suite/prepare_services.py" prepare
while IFS='=' read -r name value; do
    [[ "$name" == GENERIC_CDC_CLUSTER_ID ]] || exit 1
    export "$name=$value"
done < "$stage/standalone.env"
python3 "$suite/hosted_stage.py" trino --warehouse foundation-r
# HBAには資格情報を入れない。CDC専用規則以外は合成サーバーだけの既定。
PYTHONPATH="$root" python3 - <<'PY' > "$stage/pg-hba.conf"
from infra.cdc_control.admin import render_hba
from infra.cdc_control.config import ControlNames
print(render_hba(ControlNames()))
print("local all all trust")
print("host all all all scram-sha-256")
PY
chmod 0444 "$stage/pg-hba.conf"
export CDC_HBA_FILE="$stage/pg-hba.conf"
export CDC_SETTINGS_FILE="$stage/cdc-settings.json"
export CDC_TABLE_CONFIG_FILE="$stage/generic-cdc-tables.json"
export CDC_CONTROL_PASSWORD_FILE="$stage/control-app.password"
export CDC_ALLOW_PLAINTEXT=1
compose=(docker --context default compose --env-file "$stage/site.env" -p "$project"
    -f compose.yaml -f deploy/sources/compose.cdc.yaml
    -f "$suite/compose.services.generic-cdc-e2e.yaml"
    -f "$suite/compose.trino.generic-cdc-e2e.yaml" --profile generic-cdc-e2e)
phase=preflight
started=0
safe_snapshot_state() {
    # 失敗時もDocker/HTTPの生ログや環境変数は表示しない。
    local service container observed
    local allowed='^(created|running|paused|restarting|removing|exited|dead) [0-9]{1,3} (true|false)$'
    for service in generic-connect native-cdc trino-generic-cdc; do
        container=$("${compose[@]}" ps --all --quiet "$service" 2>/dev/null) || container=''
        [[ "$container" =~ ^[a-f0-9]{12,64}$ ]] || continue
        observed=$(docker --context default inspect --format '{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}' "$container" 2>/dev/null) || continue
        if [[ "$observed" =~ $allowed ]]; then
            printf 'GENERIC_CDC_SERVICE_STATE service=%s state=%s\n' "$service" "$observed" >&2
        fi
    done
}
safe_native_status() {
    # 最後の合成Consumerのログだけを非公開領域に収める。生ログは送らない。
    timeout 8 "${compose[@]}" logs --no-color --no-log-prefix --tail 120 native-cdc \
        > "$stage/native-status.log" 2>&1 || :
    PYTHONPATH="$root" python3 "$suite/initial_status.py" native \
        < "$stage/native-status.log" >&2
}
safe_pgadmin_status() {
    [[ -v 'diagnostics[0]' ]] || return 0
    # 最後の合成UIサービスだけを確認し、行や内部パスは送らない。
    timeout 8 "${diagnostics[@]}" logs --no-color --no-log-prefix \
        --tail 80 cdc-control-pgadmin > "$stage/pgadmin-status.log" 2>&1 || :
    python3 "$suite/pgadmin_status.py" startup < "$stage/pgadmin-status.log" >&2
}
report_pgadmin_route() {
    if [[ -f "$stage/pgadmin-loop.log" ]]; then
        python3 "$suite/pgadmin_status.py" route             < "$stage/pgadmin-loop.log" >&2
    fi
}
stop_pgadmin_forward() {
    if [[ -n "${pgadmin_forward_pid:-}" ]]; then
        kill "$pgadmin_forward_pid" >/dev/null 2>&1 || :
        wait "$pgadmin_forward_pid" 2>/dev/null || :
        pgadmin_forward_pid=''
    fi
}
stop_wrong_certificate_server() {
    if [[ -n "${wrong_cert_pid:-}" ]]; then
        kill "$wrong_cert_pid" >/dev/null 2>&1 || :
        wait "$wrong_cert_pid" 2>/dev/null || :
        wrong_cert_pid=''
    fi
}
project_resource_ids() {
    local kind="$1"
    local label="label=com.docker.compose.project=$project"
    case "$kind" in
        container) timeout 10 docker --context default ps -aq --filter "$label" ;;
        volume) timeout 10 docker --context default volume ls -q --filter "$label" ;;
        network) timeout 10 docker --context default network ls -q --filter "$label" ;;
        *) return 1 ;;
    esac
}
verify_cleanup_resources() {
    local kind ids failed=0
    for kind in container volume network; do
        if ! ids=$(project_resource_ids "$kind" 2>/dev/null); then
            printf 'GENERIC_CDC_CLEANUP_QUERY_FAILED=%s\n' "$kind" >&2
            failed=1
        elif [[ -n "$ids" ]]; then
            printf 'GENERIC_CDC_CLEANUP_RESIDUAL=%s\n' "$kind" >&2
            failed=1
        fi
    done
    return "$failed"
}
cleanup() {
    local rc=$? cleanup_failed=0
    trap - EXIT
    if ((rc)); then
        case "$phase" in pgadmin-*) report_pgadmin_route || : ;; esac
    fi
    stop_pgadmin_forward
    stop_wrong_certificate_server
    if [[ -n "${snapshot_pid:-}" ]]; then
        kill "$snapshot_pid" >/dev/null 2>&1 || :
        wait "$snapshot_pid" || :
    fi
    if [[ -n "${edge_pid:-}" ]]; then
        kill "$edge_pid" >/dev/null 2>&1 || :
        wait "$edge_pid" || :
    fi
    if [[ $started -eq 1 ]]; then
        if ((rc)); then
            case "$phase" in
                initial-*|nullable-*) safe_snapshot_state || :; safe_native_status || : ;;
                pgadmin-*) safe_pgadmin_status || : ;;
            esac
        fi
        if [[ -v 'diagnostics[0]' ]]; then
            "${diagnostics[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || {
                echo 'GENERIC_CDC_CLEANUP_COMPOSE_DOWN_FAILED' >&2
                cleanup_failed=1
            }
        else
            "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || {
                echo 'GENERIC_CDC_CLEANUP_COMPOSE_DOWN_FAILED' >&2
                cleanup_failed=1
            }
        fi
        verify_cleanup_resources || cleanup_failed=1
    fi
    if ((rc)); then printf 'GENERIC_CDC_FAILURE phase=%s\n' "$phase" >&2; fi
    # ログ・secret・bind元はランナーのこの試行専用ディレクトリだけ。
    if ! rm -rf -- "$stage" 2>/dev/null ||
        [[ -e "$stage" || -L "$stage" ]]; then
        echo 'GENERIC_CDC_CLEANUP_STAGE_UNVERIFIED' >&2
        cleanup_failed=1
    fi
    if ((cleanup_failed)); then
        echo 'GENERIC_CDC_CLEANUP=FAILED' >&2
        if ((rc == 0)); then rc=1; fi
    elif [[ "$started" -eq 1 ]]; then
        echo 'GENERIC_CDC_CLEANUP=VERIFIED'
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for kind in container volume network; do
    ids=$(project_resource_ids "$kind")
    test -z "$ids"
done
runtime_image() {
    python3 -m tests.integration.sqlserver.cdc_poc_runtime_images "$@"
}
verify_compose_recipe() {
    local scope="$1"
    shift
    if ! "$@" config --format json 2>/dev/null |
        runtime_image verify-compose "$project" "$scope"; then
        printf 'GENERIC_CDC_RUNTIME_RECIPE_UNVERIFIED=%s\n' "$scope" >&2
        return 1
    fi
}
verify_running_roles() {
    local scope="$1" service container
    shift
    local -a runner=("${compose[@]}")
    if [[ "$scope" == diagnostics ]]; then runner=("${diagnostics[@]}"); fi
    for service in "$@"; do
        container=$(timeout 10 "${runner[@]}" ps --all --quiet "$service" 2>/dev/null) || return 1
        [[ "$container" =~ ^[a-f0-9]{12,64}$ ]] || return 1
        runtime_image verify-container "$project" "$service" "$container" || return 1
    done
}
run_pinned() {
    # --rm に任せず検査完了まで保持。結果を使う前に実Image/Composeラベルを検証。
    local scope="$1" service="$2" limit="$3" nonce name container result=0 evidence
    shift 3
    local -a runner=("${compose[@]}") run_flags=()
    case "$scope/$service" in
        base/native-cdc|base/trino-readback) ;;
        diagnostics/generic-pgadmin-probe) runner=("${diagnostics[@]}") ;;
        *) return 125 ;;
    esac
    while (($#)) && [[ "$1" != -- ]]; do run_flags+=("$1"); shift; done
    [[ "${1-}" == -- ]] || return 125
    shift
    nonce=$(openssl rand -hex 8) || return 125
    [[ "$nonce" =~ ^[a-f0-9]{16}$ ]] || return 125
    name="$project-proof-$nonce"
    evidence=$(mktemp "$stage/oneoff.XXXXXXXX") || return 125
    timeout "$limit" "${runner[@]}" run --pull never --name "$name" -T --no-deps \
        "${run_flags[@]}" "$service" "$@" > "$evidence" || result=$?
    if ! container=$(timeout 10 docker --context default ps -aq \
        --filter "name=^/$name$" --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$service" 2>/dev/null) ||
        [[ ! "$container" =~ ^[a-f0-9]{12,64}$ ]] ||
        ! runtime_image verify-container "$project" "$service" "$container" >&2; then
        echo 'GENERIC_CDC_RUNTIME_ONEOFF_UNVERIFIED' >&2
        return 125
    fi
    timeout 10 docker --context default rm "$container" >/dev/null 2>&1 || return 125
    cat -- "$evidence" || return 125
    rm -- "$evidence" || return 125
    return "$result"
}
phase="runtime-image-binding"
runtime_image bind "$project"
verify_compose_recipe base "${compose[@]}"
retry() {
    local _attempt
    for _attempt in {1..90}; do
        if "$@"; then return 0; fi
        sleep 2
    done
    return 1
}
retry_for() {
    local until=$((SECONDS + $1))
    shift
    while ((SECONDS < until)); do
        if "$@"; then return 0; fi
        sleep 2
    done
    return 1
}
sql() {
    # パスワードはコンテナ内部のシェルだけで展開し、ホストのargvに渡さない。
    "${compose[@]}" exec -T generic-sqlserver bash -ec "
      export SQLCMDPASSWORD=\$MSSQL_SA_PASSWORD
      exec /opt/mssql-tools18/bin/sqlcmd -S localhost -U sa -C -b -I -i /dev/stdin
    "
}
probe_sql() { printf 'SELECT 1;\nGO\n' | sql >/dev/null 2>&1; }
broker() {
    "${compose[@]}" exec -T generic-broker /opt/kafka/bin/kafka-topics.sh         --bootstrap-server generic-broker:9092 "$@" </dev/null
}
probe_broker() { broker --list >/dev/null 2>&1; }
topic_new() {
    broker --create --topic "$1" --partitions 1 --replication-factor 1 "${@:2}"         >/dev/null 2>&1
}
connect_curl() {
    "${compose[@]}" exec -T generic-connect curl --proto '=http'         -fsS --connect-timeout 4 --max-time 12 "$@"
}
status_connect() {
    connect_curl http://127.0.0.1:8083/connectors/foundation-generic/status 2>/dev/null |
        python3 "$suite/initial_status.py" connect --quiet 2>/dev/null
}
put_connect() {
    local body="$stage/connect-put.reply" http transport=0
    python3 "$suite/prepare_services.py" "$1" > "$stage/connect-request.json"
    http=$("${compose[@]}" exec -T generic-connect curl --proto '=http' \
        --silent --show-error --connect-timeout 4 --max-time 50 \
        -X PUT -H 'Content-Type: application/json' --data-binary @- \
        --write-out '%{http_code}' --output /tmp/generic-cdc-connect-put.reply \
        http://127.0.0.1:8083/connectors/foundation-generic/config \
        < "$stage/connect-request.json" 2>"$stage/connect-put.log") || transport=$?
    if [[ "$transport" -ne 0 || ! "$http" =~ ^2[0-9][0-9]$ ]]; then
        if [[ "$http" =~ ^[0-9]{3}$ ]]; then
            printf 'GENERIC_CDC_CONNECT_PUT_HTTP=%s\n' "$http" >&2
        fi
        printf 'GENERIC_CDC_CONNECT_PUT_EXIT=%s\n' "$transport" >&2
        if [[ "$transport" -eq 0 ]]; then
            "${compose[@]}" exec -T generic-connect cat /tmp/generic-cdc-connect-put.reply \
                > "$body" 2>/dev/null || :
            python3 "$suite/initial_status.py" put < "$body" >&2
        fi
        return 1
    fi
}
connect_status_wait() {
    if retry_for 150 status_connect; then return 0; fi
    connect_curl http://127.0.0.1:8083/connectors/foundation-generic/status \
        2>/dev/null | python3 "$suite/initial_status.py" connect >&2 || :
    return 1
}
configure() {
    put_connect "$1"
    connect_status_wait
}
snapshot_broker() {
    local table expected topic
    for table in alerts channels meters; do
        case "$table" in alerts) expected=1 ;; *) expected=2 ;; esac
        topic="$prefix.cdc_generic_fixture.fresh.$table"
        timeout 8 "${compose[@]}" exec -T generic-broker /opt/kafka/bin/kafka-get-offsets.sh \
            --bootstrap-server generic-broker:9092 --topic "$topic" --time -1 \
            </dev/null 2>/dev/null |
            python3 "$suite/initial_status.py" offset --topic "$topic" \
                --count "$expected" >/dev/null || return 1
    done
}
readback() {
    # 読取専用のprobeを同一internalネットワークに置く。ホストへport公開しない。
    local stage_name="$1" evidence=${2:-/dev/null}
    shift 2
    run_pinned base trino-readback 360 -- "$stage_name" \
        --isolated-network --namespace "$ns" --logical-server "$prefix" \
        "$@" < "$evidence"
}
check_native_live() {
    local container state
    container=$(timeout 5 "${compose[@]}" ps --all --quiet native-cdc 2>/dev/null) || return 1
    [[ "$container" =~ ^[a-f0-9]{12,64}$ ]] || return 1
    state=$(timeout 5 docker --context default inspect --format '{{.State.Status}} {{.RestartCount}}' "$container" 2>/dev/null) || return 1
    # Dockerの自動再起動で最初の停止を隠さない。
    [[ "$state" == 'running 0' ]]
}
read_while_native_live() {
    local result=0
    check_native_live || return 1
    readback "$@" &
    snapshot_pid=$!
    while kill -0 "$snapshot_pid" >/dev/null 2>&1; do
        if ! check_native_live; then
            printf 'GENERIC_CDC_NATIVE_LIVENESS=STOPPED_RESTARTED_OR_UNVERIFIED\n' >&2
            # EXIT trapで読取probeの終了と診断を行う。
            return 1
        fi
        sleep 2
    done
    wait "$snapshot_pid" || result=$?
    snapshot_pid=''
    if ((result)); then return "$result"; fi
    check_native_live
}
phase=services
started=1
"${compose[@]}" up --no-build --pull never -d catalog-db catalog storage generic-sqlserver     generic-broker lakehouse trino-generic-cdc > "$stage/start.log" 2>&1
verify_running_roles base catalog-db catalog-migrate catalog storage generic-sqlserver generic-broker lakehouse trino-generic-cdc
retry probe_sql
retry probe_broker
for name in config offset status; do
    topic_new "$prefix-$name" --config cleanup.policy=compact
done
topic_new "$prefix-schemas" --config cleanup.policy=delete \
    --config retention.ms=-1 --config retention.bytes=-1
for name in alerts channels meters segments; do
    topic_new "$prefix.cdc_generic_fixture.fresh.$name"
done
topic_new "$prefix.cdc_generic_fixture.stage_area.___"
phase=synthetic-sql
sql < "$suite/10-create.sql" >/dev/null 2>&1
# 初回の履歴に追加候補のDDLを含める。選択設定への追加は後段。
sql < "$suite/30-expand.sql" >/dev/null 2>&1
sql < "$stage/reader-setup.sql" >/dev/null 2>&1
phase=control
run_pinned base native-cdc 120 -v "$stage:/run/generic-cdc-bootstrap:ro" --entrypoint python -- - bootstrap < "$suite/control_probe.py"
if ((diagnostics_requested)); then
    phase=postgres-role-diagnostics
    run_pinned base native-cdc 120 -v "$stage:/run/generic-cdc-bootstrap:ro" --entrypoint python -- - roles < "$suite/control_probe.py"
else
    echo 'GENERIC_CDC_DETAILED_POSTGRES_DIAGNOSTICS=NOT_RUN_ONSITE_REQUIRED'
fi
phase="initial-connect-start"
timeout 150 "${compose[@]}" up --no-build --pull never -d generic-connect > "$stage/connect.log" 2>&1
phase="initial-connect-rest"
probe_connect() { connect_curl http://127.0.0.1:8083/ >/dev/null 2>&1; }
retry_for 120 probe_connect
phase="initial-connect-platform-plugin"
arch=$(timeout 10 "${compose[@]}" exec -T generic-connect uname -m 2>/dev/null || :)
case "$arch" in
    x86_64) arch=linux/amd64 ;;
    aarch64) arch=linux/arm64 ;;
    *) arch=UNAVAILABLE ;;
esac
printf 'GENERIC_CDC_CONNECT_ARCHITECTURE=%s\n' "$arch"
connect_curl http://127.0.0.1:8083/connector-plugins 2>/dev/null |
    python3 "$suite/initial_status.py" connect-plugin
echo 'GENERIC_CDC_CONNECT_CONFIGURED_TAG=quay.io/debezium/connect:3.6.4.Final'
commit=$(git rev-parse --verify HEAD 2>/dev/null || :)
[[ "$commit" =~ ^[0-9a-f]{40}$ ]] || commit=UNAVAILABLE
printf 'GENERIC_CDC_GIT_SHA=%s\n' "$commit"
printf 'GENERIC_CDC_GITHUB_RUN_ID=%s\n' "$([[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]{1,25}$ ]] && echo "$GITHUB_RUN_ID" || echo UNAVAILABLE)"
# 以下は取得不能でも機能試験を止めない。応答本文は出力しない。
{ connect_curl http://127.0.0.1:8083/ 2>/dev/null || :; } |
    python3 "$suite/initial_status.py" connect-worker || :
{ timeout 15 "${compose[@]}" exec -T generic-connect java -version 2>&1 || :; } |
    python3 "$suite/initial_status.py" connect-java || :
connect_container=$(timeout 10 "${compose[@]}" ps --quiet generic-connect 2>/dev/null || :)
connect_engine_image=''
if [[ "$connect_container" =~ ^[a-f0-9]{12,64}$ ]]; then
    connect_engine_image=$(timeout 10 docker --context default inspect \
        --type container --format '{{.Image}}' "$connect_container" 2>/dev/null || :)
fi
{
    if [[ "$connect_engine_image" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        connect_repo_digests=$(timeout 10 docker --context default image inspect \
            --format '{{json .RepoDigests}}' "$connect_engine_image" 2>/dev/null || :)
        printf '{"image_id":"%s","repo_digests":%s}\n' \
            "$connect_engine_image" "${connect_repo_digests:-null}"
    fi
} | python3 "$suite/initial_status.py" connect-image || :
phase="initial-connect-put"
put_connect apply
phase="initial-connect-task"
connect_status_wait
echo "GENERIC_CDC_CONNECT_AND_TASK=RUNNING"
phase="initial-kafka-snapshot-offsets"
retry_for 240 snapshot_broker
printf 'GENERIC_CDC_INITIAL_PASS=kafka-snapshot-offsets\n'
phase="initial-consumer-start"
"${compose[@]}" up --no-build --pull never -d --wait --wait-timeout 150 native-cdc > "$stage/native-cdc.log" 2>&1
verify_running_roles base native-cdc
phase="initial-trino-ready"
read_while_native_live ready /dev/null
phase="initial-trino-snapshot"
read_while_native_live snapshot /dev/null
phase="initial-consumer-checkpoints"
# ストリーミングの書込みより前に、各初期offsetと実制御DBを照合する。
run_pinned base native-cdc 150 -v "$stage:/run/generic-cdc-bootstrap:ro" --entrypoint python -- - "$prefix" 0 snapshot < "$suite/commit_readback.py"
echo 'GENERIC_CDC_INITIAL_SNAPSHOT_VERIFIED'
phase="connect-restart-continuity"
connect_offset() {
    connect_curl http://127.0.0.1:8083/connectors/foundation-generic/offsets 2>/dev/null |
        python3 "$suite/initial_status.py" connect-offset
}
schema_history_end() {
    timeout 10 "${compose[@]}" exec -T generic-broker /opt/kafka/bin/kafka-get-offsets.sh \
        --bootstrap-server generic-broker:9092 --topic "$prefix-schemas" --time -1 \
        </dev/null 2>/dev/null
}
connect_before=$(retry_for 90 connect_offset)
history_before=$(schema_history_end)
[[ "$history_before" == "$prefix-schemas:0:"* ]]
[[ "${history_before##*:}" =~ ^[1-9][0-9]*$ ]]
timeout 90 "${compose[@]}" restart generic-connect > "$stage/connect-restart.log" 2>&1
retry_for 120 probe_connect
connect_status_wait
[[ "$(retry_for 90 connect_offset)" == "$connect_before" ]]
[[ "$(schema_history_end)" == "$history_before" ]]
snapshot_broker
echo 'GENERIC_CDC_CONNECT_OFFSET_AND_HISTORY_RESTORED'
phase=stream
sql < "$suite/20-stream.sql" >/dev/null 2>&1
readback stream /dev/null
echo 'GENERIC_CDC_CONNECT_RESTART_STREAM_PASS'
phase=split-key-live-view
readback routing-divergence /dev/null
phase=physical-nullable-column
sql < "$suite/25-nullable-column.sql" >/dev/null 2>&1
readback physical-nullable /dev/null
phase=expanded-source
"${compose[@]}" stop native-cdc >/dev/null
cp -- "$suite/generic-cdc-tables-expanded.json" "$stage/generic-cdc-tables.json"
configure expand
"${compose[@]}" up --no-build --pull never -d --force-recreate native-cdc > "$stage/native-expand.log" 2>&1
verify_running_roles base native-cdc
sql < "$suite/40-expand-stream.sql" >/dev/null 2>&1
readback expanded /dev/null
phase=nullable-poison
# nullableの合成昇格はchannelsだけ。旧captureの後続は投入せず、
# metersの実障害検証に別スキーマを混ぜない。
sql <<'SQL' >/dev/null 2>&1
USE [cdc_generic_fixture];
UPDATE [fresh].[channels] SET [label]=N'Nullable anchor'
WHERE [meter_id]=101 AND [channel_id]=2;
GO
SQL
read_while_native_live nullable-anchor /dev/null
phase="nullable-kafka-produce"
"${compose[@]}" exec -T native-cdc python - "$prefix"     < "$suite/kafka_fixture.py" > "$stage/fixture-offsets.json"
phase="nullable-poison-readback"
read_while_native_live mutations "$stage/fixture-offsets.json" --broker-evidence -
control_read() {
    run_pinned base native-cdc 150 -v "$stage:/run/generic-cdc-bootstrap:ro" --entrypoint python -- - "$prefix" "$@" < "$suite/commit_readback.py"
}
boundary_rows() {
    readback boundary-rows /dev/null --offset "$1" --fault "$2"
}
iceberg_identity() {
    run_pinned base native-cdc 120 --entrypoint python -- - "$ns" < "$suite/iceberg_identity.py"
}
phase=restart-checkpoint-before
restart_offset=$(control_read 0 initial meters)
[[ "$restart_offset" =~ ^[0-9]+$ ]]
boundary_rows "$restart_offset" raw
phase=restart-native
"${compose[@]}" restart native-cdc >/dev/null
verify_running_roles base native-cdc
check_native_live
phase=restart-new-sql-delivery
sql <<'SQL' >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES (202,N'Post restart fixture',1.625);
GO
SQL
control_read "$restart_offset" restored meters
read_while_native_live boundary-rows /dev/null --offset "$restart_offset" --fault restored
echo 'GENERIC_CDC_CONSUMER_RESTART_PROGRESS_PASS'
for boundary in raw bronze before after; do
    phase="commit-$boundary"
    # SQLの新規配送だけを対象とし、従来のKafka位置には触れない。
    "${compose[@]}" stop native-cdc >/dev/null
    offset=$(control_read 0 initial)
    [[ "$offset" =~ ^[0-9]+$ ]]
    boundary_rows "$offset" raw
    baseline_iceberg=$(iceberg_identity)
    case "$boundary" in
        raw) key=192 ;;
        bronze) key=193 ;;
        before) key=194 ;;
        after) key=195 ;;
    esac
    sql <<SQL >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES ($key,N'Commit boundary',1.125);
GO
SQL
    control_read "$offset" new
    result=0
    run_pinned base native-cdc 180 --entrypoint python -- - "$prefix" "$offset" "$boundary" < "$suite/commit_fault.py"         > "$stage/cdc-fault.log" 2>&1 || result=$?
    [[ "$result" -eq 71 ]]
    grep -qx "FIXTURE_COMMIT_CRASH=$boundary" "$stage/cdc-fault.log"
    control_read "$offset" "$boundary"
    boundary_rows "$offset" "$boundary"
    failed_iceberg=$(iceberg_identity)
    printf '%s\n' "$failed_iceberg" |
        python3 "$suite/iceberg_identity.py" compare "$baseline_iceberg" "$boundary"
    "${compose[@]}" up --no-build --pull never -d native-cdc > "$stage/native-fault-restart.log" 2>&1
    verify_running_roles base native-cdc
    control_read "$offset" restored
    boundary_rows "$offset" restored
    iceberg_identity |
        python3 "$suite/iceberg_identity.py" compare "$failed_iceberg" "recover-$boundary"
done
run_dependency_outage_diagnostics() {
    check_outage_before() {
        boundary_rows "$1" outage
        baseline_iceberg=$(iceberg_identity)
    }
    check_outage_failed() {
        boundary_rows "$1" outage
        failed_iceberg=$(iceberg_identity)
        printf '%s\n' "$failed_iceberg" |
            python3 "$suite/iceberg_identity.py" compare "$baseline_iceberg" outage
    }
    check_outage_recovered() {
        boundary_rows "$1" restored
        iceberg_identity |
            python3 "$suite/iceberg_identity.py" compare "$failed_iceberg" recover-outage
    }
    for dependency in catalog storage; do
        phase="outage-$dependency"
        "${compose[@]}" stop native-cdc >/dev/null
        offset=$(control_read 0 initial)
        [[ "$offset" =~ ^[0-9]+$ ]]
        case "$dependency" in catalog) key=197 ;; storage) key=198 ;; esac
        check_outage_before "$offset"
        "${compose[@]}" stop "$dependency" >/dev/null
        sql <<SQL >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES ($key,N'Unavailable dependency',2.625);
GO
SQL
        control_read "$offset" new
        result=0
        run_pinned base native-cdc 240 --         > "$stage/outage.log" 2>&1 || result=$?
        [[ "$result" -eq 1 ]]
        # 実際のプロセス失敗後にKafkaとPostgreSQLを独立して読む。
        control_read "$offset" outage
        "${compose[@]}" up --no-build --pull never -d --wait --wait-timeout 120 "$dependency"         > "$stage/dependency-restart.log" 2>&1
        verify_running_roles base "$dependency"
        check_outage_failed "$offset"
        "${compose[@]}" up --no-build --pull never -d native-cdc > "$stage/outage-restart.log" 2>&1
        verify_running_roles base native-cdc
        control_read "$offset" restored
        check_outage_recovered "$offset"
        printf 'GENERIC_CDC_DEPENDENCY_RECOVERED=%s\n' "$dependency"
    done
    phase=postgres-outage
    "${compose[@]}" stop native-cdc >/dev/null
    offset=$(control_read 0 initial)
    [[ "$offset" =~ ^[0-9]+$ ]]
    check_outage_before "$offset"
    "${compose[@]}" stop catalog-db >/dev/null
    sql <<'SQL' >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES (203,N'Control DB unavailable',2.625);
GO
SQL
    result=0
    run_pinned base native-cdc 150 --     > "$stage/pg-outage.log" 2>&1 || result=$?
    [[ "$result" -eq 1 ]]
    "${compose[@]}" up --no-build --pull never -d --wait --wait-timeout 120 catalog-db     > "$stage/pg-start.log" 2>&1
    verify_running_roles base catalog-db
    # PostgreSQLへの接続が復帰してもConsumer再起動前は両方の位置が動かない。
    control_read "$offset" outage
    check_outage_failed "$offset"
    "${compose[@]}" up --no-build --pull never -d native-cdc > "$stage/pg-recover.log" 2>&1
    verify_running_roles base native-cdc
    control_read "$offset" restored
    check_outage_recovered "$offset"
    printf 'GENERIC_CDC_DEPENDENCY_RECOVERED=%s\n' catalog-db
}
if ((diagnostics_requested)); then
    run_dependency_outage_diagnostics
else
    echo 'GENERIC_CDC_DEPENDENCY_OUTAGES=NOT_RUN_ONSITE_REQUIRED'
fi
phase=edge-outbox
edge_pid=''
edge_python="${GENERIC_CDC_EDGE_PYTHON:?locked Edge fixture environment required}"
PYTHONPATH="$root" "$edge_python" "$suite/edge_isolation.py"     > "$stage/edge-fixture.log" 2>&1 &
edge_pid=$!
for mode in offline replay; do
    ready() { test "$(cat "$stage/edge-$mode.ready" 2>/dev/null)" = confirmed; }
    retry ready
    offset=$(control_read 0 initial)
    [[ "$offset" =~ ^[0-9]+$ ]]
    case "$mode" in offline) key=199 ;; replay) key=200 ;; esac
    sql <<SQL >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES ($key,N'Edge independent',2.625);
GO
SQL
    control_read "$offset" restored
    printf 'confirmed\n' > "$stage/edge-$mode.cdc"
done
wait "$edge_pid"
edge_pid=''
grep -qx GENERIC_CDC_EDGE_OUTBOX_ISOLATION_PASS "$stage/edge-fixture.log"
echo 'GENERIC_CDC_EDGE_OUTBOX_ISOLATION_PASS'
phase=raw-parity
"${compose[@]}" exec -T native-cdc python - "$prefix"     < "$suite/kafka_readback.py" > "$stage/broker-evidence.json"
readback raw-parity "$stage/broker-evidence.json" --broker-evidence -
phase=bounded-replay
"${compose[@]}" stop native-cdc >/dev/null
replay_offset=$(control_read 0 initial)
run_pinned base native-cdc 120 --entrypoint python -- - "$prefix" < "$suite/replay_probe.py"
test "$(control_read 0 initial)" = "$replay_offset"
"${compose[@]}" up --no-build --pull never -d native-cdc > "$stage/replay-restart.log" 2>&1
verify_running_roles base native-cdc
pg() {
    "${compose[@]}" exec -T catalog-db psql -X -qAt -v ON_ERROR_STOP=1         --username lakekeeper --dbname "$1" "${@:2}"
}

# 診断用の復元操作は既定のHostedスモークから分離する。
run_restore_diagnostics() {
    local backup_offset restore_result restored_native_status actual
    phase=postgres-logical-restore
    # 先に実制御DBを論理保存し、その後に実CDCを1件進める。
    backup_offset=$(control_read 0 initial)
    [[ "$backup_offset" =~ ^[0-9]+$ ]]
    restore_tool() {
        run_pinned base native-cdc 150 -v "$stage:/run/generic-cdc-bootstrap" --entrypoint python -- - "$1" --fixture-prefix "$prefix" < "$suite/control_backup_probe.py"
    }
    restore_tool backup
    test -s "$stage/control-backup.bin" && test -s "$stage/control-receipt.json"
    # 受入専用に、アーカイブのバイト列から別のハッシュ照合値を用意する。
    sha256sum -- "$stage/control-backup.bin" | cut -d ' ' -f 1 > "$stage/control-authorized-archive.sha256"
    "${compose[@]}" stop native-cdc >/dev/null
    # Docker bindが参照するinodeはそのままに、合成HBAの規則順だけを更新する。
    chmod 0600 "$stage/pg-hba.conf"
    PYTHONPATH="$root" python3 - <<'PY_HBA' > "$stage/pg-hba.conf"
from infra.cdc_control.admin import render_hba
from infra.cdc_control.config import ControlNames
print(render_hba(ControlNames(
    database="foundation_r_cdc_control_restore_check",
    migrator="foundation_r_cdc_restore_migrator",
    app="foundation_r_cdc_restore_app",
    reader="foundation_r_cdc_restore_reader",
)))
print(render_hba(ControlNames()))
print("local all all trust")
print("host all all all scram-sha-256")
PY_HBA
    chmod 0444 "$stage/pg-hba.conf"
    pg postgres -c 'SELECT pg_reload_conf()' | grep -qx t
    restore_tool restore
    observe_restore() {
        run_pinned base native-cdc 150 \
            -v "$stage:/run/generic-cdc-bootstrap:ro" --entrypoint python -- \
            - "$prefix" "$1" < "$suite/restore_observer.py"
    }
    restore_readonly() {
        local expectation="$1" before after observed rc=0
        before=$(observe_restore "$expectation")
        CDC_SETTINGS_FILE="$stage/restore-reader-settings.json" \
            CDC_CONTROL_PASSWORD_FILE="$stage/restore-reader.password" \
            run_pinned base native-cdc 140 -v "$stage/restore-completed.json:/run/cdc/restore-completed.json:ro" -- python -m native.cdc reconcile-restored \
                > "$stage/restore-readonly.log" 2>&1 || rc=$?
        after=$(observe_restore "$expectation")
        if [[ "$before" != "$after" ]]; then
            printf 'GENERIC_CDC_RESTORE_READONLY_CHANGED_EVIDENCE\n' >&2
            return 1
        fi
        case "$expectation" in
            matches)
                [[ "$rc" -eq 0 ]]
                grep -qx '{"event": "cdc.restore_reconciled", "partitions": 5}' \
                    "$stage/restore-readonly.log"
                ;;
            stale)
                [[ "$rc" -eq 1 ]]
                observed=$(PYTHONPATH="$root" python3 "$suite/initial_status.py" \
                    native < "$stage/restore-readonly.log")
                grep -qx 'GENERIC_CDC_NATIVE_STATUS runtime-stopped code=KAFKA_CHECKPOINT_DIVERGED' \
                    <<< "$observed"
                ;;
            *) return 1 ;;
        esac
        printf 'GENERIC_CDC_RESTORE_READONLY_PASS=%s\n' "$expectation"
    }
    phase="postgres-readonly-restore-matches"
    restore_readonly matches
    phase="postgres-advance-original"
    "${compose[@]}" up --no-build --pull never -d native-cdc > "$stage/after-restore-start.log" 2>&1
    verify_running_roles base native-cdc
    sql <<'SQL' >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES (196,N'After control dump',2.625);
GO
SQL
    control_read "$backup_offset" restored
    "${compose[@]}" stop native-cdc >/dev/null
    phase="postgres-readonly-restore-stale"
    restore_readonly stale
    phase="postgres-synthetic-restart-handoff"
    restore_tool handoff
    phase=postgres-outdated-reconciliation
    restore_result=0
    CDC_SETTINGS_FILE="$stage/restore-settings.json" CDC_CONTROL_PASSWORD_FILE="$stage/restore-app.password"     run_pinned base native-cdc 140 --     > "$stage/restore-reconcile.log" 2>&1 || restore_result=$?
    restored_native_status=$(PYTHONPATH="$root" python3 "$suite/initial_status.py"     native < "$stage/restore-reconcile.log")
    printf '%s\n' "$restored_native_status"
    [[ "$restore_result" -eq 1 ]]
    grep -qx 'GENERIC_CDC_NATIVE_STATUS runtime-stopped code=KAFKA_CHECKPOINT_DIVERGED'     <<< "$restored_native_status"
    actual=$(pg foundation_r_cdc_control_restore_check -c "
      SELECT b.reason_code
      FROM cdc_control.cdc_source_blocks b
      JOIN cdc_control.cdc_sources s USING (source_id)
      WHERE b.resolved_at IS NULL AND s.source_table = 'meters'")
    [[ "$actual" == KAFKA_CHECKPOINT_DIVERGED ]]
    # 本来の制御DBでは直近の確定点が維持される。
    control_read "$backup_offset" restored
    echo 'GENERIC_CDC_POSTGRES_RESTORE_STALE_BLOCK_PASS'
}

if ((diagnostics_requested)); then
    run_restore_diagnostics
else
    echo 'GENERIC_CDC_POSTGRES_BACKUP_RESTORE=NOT_RUN_ONSITE_REQUIRED'
fi
if ((diagnostics_requested)); then
    phase="pgadmin-prepare"
    mapfile -t network_ids < <(docker --context default network ls -q)
    docker --context default network inspect --format '{{range .IPAM.Config}}{{.Subnet}}{{"\n"}}{{end}}'     "${network_ids[@]}" > "$stage/occupied-subnets"
    CDC_PGADMIN_SUBNET=$(python3 - "$stage/occupied-subnets" <<'PY_NET'
import ipaddress, sys
active = [ipaddress.ip_network(net) for net in open(sys.argv[1]).read().split()]
assert len(active) >= 2
for n in range(1, 255):
    candidate = ipaddress.ip_network(f"10.248.{n}.0/26")
    if not any(x.version == 4 and x.overlaps(candidate) for x in active):
        print(candidate)
        break
else:
    raise SystemExit("FIXTURE_PGADMIN_NO_ISOLATED_CIDR")
PY_NET
    )
    export CDC_PGADMIN_SUBNET
    # pgAdmin 9.19 rejects .invalid even without deliverability checks.
    # The reserved documentation domain is used only for the disposable login.
    export CDC_PGADMIN_EMAIL='synthetic-pgadmin@example.com'
    export CDC_PGADMIN_PASSWORD_FILE="$stage/pgadmin.password"
    export CDC_PGADMIN_TLS_CERT="$stage/pgadmin.cert"
    export CDC_PGADMIN_TLS_KEY="$stage/pgadmin.key"
    openssl rand -hex 32 > "$CDC_PGADMIN_PASSWORD_FILE"
    make_pgadmin_tls_leaf() {
        openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj /CN=127.0.0.1 \
            -addext subjectAltName=IP:127.0.0.1 \
            -addext basicConstraints=critical,CA:FALSE \
            -addext keyUsage=critical,digitalSignature,keyEncipherment \
            -addext extendedKeyUsage=serverAuth \
            -keyout "$1" -out "$2" >> "$stage/cert.log" 2>&1
    }
    make_pgadmin_tls_leaf "$CDC_PGADMIN_TLS_KEY" "$CDC_PGADMIN_TLS_CERT"
    make_pgadmin_tls_leaf "$stage/pgadmin-wrong.key" "$stage/pgadmin-wrong.cert"
    if cmp -s "$CDC_PGADMIN_TLS_CERT" "$stage/pgadmin-wrong.cert"; then
        echo 'GENERIC_CDC_PGADMIN_NEGATIVE_CERT_NOT_DISTINCT' >&2
        exit 1
    fi
    chmod 0600 "$stage/pgadmin-wrong.key" "$stage/pgadmin-wrong.cert"
    cat > "$stage/pgadmin-servers.json" <<'JSON_SERVER'
{"Servers":{"1":{"Name":"Synthetic CDC Reader","Group":"Synthetic CDC Sources","Host":"catalog-db-control-admin","Port":5432,"MaintenanceDB":"foundation_r_cdc_control","Username":"foundation_r_cdc_control_reader","SSLMode":"disable"}}}
JSON_SERVER
    # 作成者のみ通過できる0700の合成ステージの中のbindファイル。
    chmod 0444 "$CDC_PGADMIN_PASSWORD_FILE" "$CDC_PGADMIN_TLS_CERT"     "$CDC_PGADMIN_TLS_KEY" "$stage/pgadmin-servers.json"
    chmod 0600 "$stage/pg-hba.conf"
    PYTHONPATH="$root" python3 - "$stage/occupied-subnets" <<'PY_HBA' > "$stage/pg-hba.conf"
import os, sys
from infra.cdc_control.admin import render_hba
from infra.cdc_control.config import ControlNames
names = ControlNames(diagnostics_subnet=os.environ["CDC_PGADMIN_SUBNET"])
print(render_hba(names, occupied_subnets=tuple(open(sys.argv[1]).read().split())))
print(render_hba(ControlNames(
    database="foundation_r_cdc_control_restore_check",
    migrator="foundation_r_cdc_restore_migrator",
    app="foundation_r_cdc_restore_app",
    reader="foundation_r_cdc_restore_reader",
)))
print("local all all trust")
print("host all all all scram-sha-256")
PY_HBA
    chmod 0444 "$stage/pg-hba.conf"
    diagnostics=("${compose[@]}" -f deploy/operations/compose.cdc-control-pgadmin.yaml
        -f "$suite/compose.pgadmin.generic-cdc-e2e.yaml" --profile cdc-control-diagnostics)
    phase="pgadmin-image-binding"
    verify_compose_recipe diagnostics "${diagnostics[@]}"
    phase="pgadmin-compose-start"
    "${diagnostics[@]}" up --no-build --pull never -d --wait --wait-timeout 120 catalog-db cdc-control-pgadmin     > "$stage/pgadmin-start.log" 2>&1
    verify_running_roles diagnostics catalog-db cdc-control-pgadmin
    phase="pgadmin-network-roles"
    run_pinned diagnostics generic-pgadmin-probe 120 -- - "$CDC_PGADMIN_SUBNET" < "$suite/pgadmin_db_probe.py"
    phase="pgadmin-internal-tls"
    # pgAdminのコンテナーrunningとは別に、GunicornのTLS準備を内部IPv4で確認。
    # 内部探針の TCP 待機60秒 + 単発 TLS 15秒に Docker exec/DNS の余裕を残す。
    timeout 95 "${diagnostics[@]}" exec -T cdc-control-pgadmin /venv/bin/python3 -     < "$suite/pgadmin_tls_probe.py"
    phase="pgadmin-private-route"
    # 実製品と同じ専用TLS中継を使う。Composeからのホストport公開はない。
    python3 "$root/scripts/cdc_pgadmin_loopback.py" --project "$project" \
        --tls-cert "$CDC_PGADMIN_TLS_CERT" --port 0 --seconds 600 \
        > "$stage/pgadmin-loop.ready" 2> "$stage/pgadmin-loop.log" &
    pgadmin_forward_pid=$!
    wait_pgadmin_forward() {
        local until=$((SECONDS + 45))
        while ((SECONDS < until)); do
            if ! kill -0 "$pgadmin_forward_pid" 2>/dev/null; then
                wait "$pgadmin_forward_pid" 2>/dev/null || :
                pgadmin_forward_pid=''
                printf 'GENERIC_CDC_PGADMIN_ROUTE_READY=EXITED\n' >&2
                return 1
            fi
            if [[ -s "$stage/pgadmin-loop.ready" ]]; then return 0; fi
            sleep 1
        done
        printf 'GENERIC_CDC_PGADMIN_ROUTE_READY=TIMEOUT\n' >&2
        return 1
    }
    wait_pgadmin_forward
    pgadmin=$(python3 "$suite/pgadmin_status.py" ready < "$stage/pgadmin-loop.ready")
    printf '%s\n' "$pgadmin" | python3 "$suite/pgadmin_status.py" port
    phase="pgadmin-tls-readiness"
    probe_ui() { curl --noproxy '*' --cacert "$CDC_PGADMIN_TLS_CERT" -fsS "https://$pgadmin/login" >/dev/null 2>&1; }
    retry_for 150 probe_ui
    phase="pgadmin-browser-trust"
    # Chromium M146+ uses the private HOME NSS DB. P trusts only this exact TLS peer.
    chrome_home="$stage/chromium-home"
    nss="$chrome_home/.local/share/pki/nssdb"
    mkdir -p "$nss"
    certutil -N --empty-password -d "sql:$nss" > "$stage/certutil.log" 2>&1
    certutil -A -d "sql:$nss" -t 'P,,' -n synthetic-pgadmin-leaf \
        -i "$CDC_PGADMIN_TLS_CERT" >> "$stage/certutil.log" 2>&1
    chmod 0600 "$nss"/*.db
    python3 "$suite/pgadmin_wrong_cert.py" "$stage" > "$stage/wrong-cert.ready" &
    wrong_cert_pid=$!
    wrong_cert_ready() {
        kill -0 "$wrong_cert_pid" 2>/dev/null &&
            [[ -s "$stage/wrong-cert.ready" ]]
    }
    retry_for 15 wrong_cert_ready
    wrong_endpoint=$(cat "$stage/wrong-cert.ready")
    printf '%s\n' "$wrong_endpoint" | python3 "$suite/pgadmin_status.py" port
    phase="pgadmin-reader-browser"
    node "$suite/pgadmin_browser.mjs" "https://$pgadmin" "$stage" \
        "$CDC_PGADMIN_EMAIL" "https://$wrong_endpoint"
    kill -0 "$wrong_cert_pid"
    [[ ! -e "$stage/wrong-cert-http-reached" ]]
    stop_wrong_certificate_server
    phase="pgadmin-off-cdc"
    kill -0 "$pgadmin_forward_pid"
    stop_pgadmin_forward
    "${diagnostics[@]}" stop cdc-control-pgadmin >/dev/null
    offset=$(control_read 0 initial)
    "${diagnostics[@]}" up --no-build --pull never -d native-cdc > "$stage/ui-off-cdc.log" 2>&1
    verify_running_roles diagnostics native-cdc
    sql <<'SQL' >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[meters] ([meter_id],[label],[reading])
VALUES (201,N'pgAdmin stopped',1.625);
GO
SQL
    control_read "$offset" restored
    echo 'GENERIC_CDC_PGADMIN_OFF_CDC_PROGRESS_PASS'
else
    echo 'GENERIC_CDC_PGADMIN_RUNTIME=NOT_RUN_ONSITE_REQUIRED'
fi
# 保持切れ等の隔離検査に先立ちConsumerを止める。
phase=isolated-stop-consumer
"${compose[@]}" stop native-cdc >/dev/null
# 以降は本ランナーで作った合成groupとtopic以外を指定しない。
only_table() {
    python3 - "$suite/generic-cdc-tables-expanded.json" "$1" <<'PY_TABLE' > "$stage/one-table.json"
import json, sys
data = json.load(open(sys.argv[1]))
data["tables"] = [row for row in data["tables"] if row["table"] == sys.argv[2]]
if len(data["tables"]) != 1:
    raise SystemExit("FIXTURE_ONE_TABLE_MISMATCH")
print(json.dumps(data))
PY_TABLE
}
expect_blocked() {
    local reason="$1" table="$2" rc=0 observed
    CDC_TABLE_CONFIG_FILE="$stage/one-table.json"         run_pinned base native-cdc 150 --         > "$stage/blocked.log" 2>&1 || rc=$?
    # 実ランタイムの停止理由とDB証跡を別々に確認する。
    printf 'GENERIC_CDC_EXPECT_BLOCKED_EXIT=%s\n' "$rc"
    local status
    status=$(PYTHONPATH="$root" python3 "$suite/initial_status.py" \
        native < "$stage/blocked.log")
    printf '%s\n' "$status"
    [[ "$rc" -eq 1 ]]
    grep -qx "GENERIC_CDC_NATIVE_STATUS runtime-stopped code=$reason" \
        <<< "$status"
    observed=$(pg foundation_r_cdc_control -c "
      SELECT b.reason_code
      FROM cdc_control.cdc_source_blocks b
      JOIN cdc_control.cdc_sources s USING (source_id)
      WHERE b.resolved_at IS NULL AND s.source_table = '$table'")
    if [[ "$observed" != "$reason" ]]; then
        echo 'GENERIC_CDC_EXPECT_BLOCKED=CONTROL_ROW_UNVERIFIED' >&2
        return 1
    fi
    echo 'GENERIC_CDC_EXPECT_BLOCKED=CONTROL_ROW_VERIFIED'
}
run_forced_offset_reset_diagnostics() {
    phase=isolated-offset-reset-baseline
    initial=$(control_read 0 initial meters)
    [[ "$initial" =~ ^[0-9]+$ && "$initial" -gt 1 ]]
    reset_topic="$prefix.cdc_generic_fixture.fresh.meters"
    reset_group="$prefix-generic-consumer"
    phase=isolated-offset-reset-group-empty
    reset_group_empty() {
        # --state is read-only. An active group can make --reset-offsets return
        # zero without applying anything; never retry the mutation.
        timeout 8 "${compose[@]}" exec -T generic-broker \
            /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server generic-broker:9092 \
            --group "$reset_group" --describe --state </dev/null \
            > "$stage/reset-state.log" 2> "$stage/reset-state.err" || return 1
        python3 "$suite/initial_status.py" empty-group --group "$reset_group" \
            < "$stage/reset-state.log"
    }
    retry_for 45 reset_group_empty
    echo 'GENERIC_CDC_KAFKA_RESET_GROUP_EMPTY_VERIFIED'
    phase=isolated-offset-reset-write
    "${compose[@]}" exec -T generic-broker     /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server generic-broker:9092     --group "$reset_group" --topic "$reset_topic:0"     --reset-offsets --to-offset "$((initial-1))" --execute </dev/null     > "$stage/reset.log" 2>&1
    phase=isolated-offset-reset-readback
    if ! control_read "$initial" reset meters; then
        echo 'GENERIC_CDC_KAFKA_RESET_NOT_PROVEN' >&2
        exit 1
    fi
    phase=isolated-offset-reset-config
    only_table meters
    phase=isolated-offset-reset-native
    expect_blocked KAFKA_CHECKPOINT_DIVERGED meters
    phase=isolated-offset-reset-preserved
    control_read "$initial" reset meters
}
if ((diagnostics_requested)); then
    run_forced_offset_reset_diagnostics
else
    echo 'GENERIC_CDC_FORCED_OFFSET_RESET=NOT_RUN_ONSITE_REQUIRED'
fi
phase=isolated-retention-gap
initial=$(control_read 0 initial segments)
[[ "$initial" =~ ^[0-9]+$ && "$initial" -gt 0 ]]
sql <<'SQL' >/dev/null 2>&1
USE [cdc_generic_fixture];
INSERT INTO [fresh].[segments] VALUES (9003,N'Expired fixture',NULL);
GO
SQL
control_read "$initial" new segments
gap_topic="$prefix.cdc_generic_fixture.fresh.segments"
printf '{"version":1,"partitions":[{"topic":"%s","partition":0,"offset":%d}]}\n'     "$gap_topic" "$((initial+1))" | "${compose[@]}" exec -T generic-broker     /opt/kafka/bin/kafka-delete-records.sh --bootstrap-server generic-broker:9092     --offset-json-file /dev/stdin > "$stage/delete-records.log" 2>&1
only_table segments
expect_blocked KAFKA_RETENTION_GAP_OR_RESET segments
control_read "$initial" retention segments
for shape in missing wrong; do
    phase="isolated-capture-marker-$shape"
    case "$shape" in
      missing) table=channels; reason=CAPTURE_ATTESTATION_MISSING ;;
      wrong) table=計測点; reason=CAPTURE_GENERATION_CHANGED ;;
    esac
    offset=$(control_read 0 initial "$table")
    delivered=$(run_pinned base native-cdc 120 --entrypoint python -- - "$prefix" "$shape" < "$suite/kafka_fixture.py")
    [[ "$offset" == "$delivered" ]]
    only_table "$table"
    expect_blocked "$reason" "$table"
    control_read "$offset" bad-marker "$table"
    readback bad-marker /dev/null --offset "$offset" --marker "$shape"
done
phase=final-event-ids
readback unique-event-ids /dev/null
phase=complete
# 単独でoverall E2Eとは呼ばない。障害受入は別の必須ステップ。
echo 'GENERIC_CDC_SQL_TO_TRINO_PHASES_PASS'
