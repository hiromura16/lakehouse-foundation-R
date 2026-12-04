#!/usr/bin/env bash
# 使い捨てrunnerのみに実行イメージを組み立てて保存・照合する。
set -Eeuo pipefail
umask 077
repository="${GITHUB_REPOSITORY:-}"
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ||
  "${RUNNER_OS:-}" != Linux || "${repository,,}" != hiromura16/lakehouse-foundation-r ||
  "$(uname -m)" != x86_64 ]]; then
  printf '%s\n' 'CDC_INFRA_HOSTED_AMD64_ONLY' >&2
  exit 1
fi

out=$(mktemp -d "${RUNNER_TEMP:?}/cdc-infrastructure-oci.XXXXXX")
printf 'CDC_INFRA_ARCHIVES_DIR=%s\n' "$out" >> "${GITHUB_ENV:?}"
python3 scripts/cdc_infrastructure_images.py registry --connect-receipt "$out/connect-source.json"
builder="foundation-r-cdc-poc-$(openssl rand -hex 8)"
builder_image=$(python3 scripts/cdc_infrastructure_images.py builder-ref)
docker --context default buildx create --name "$builder" --driver docker-container \
  --driver-opt "image=$builder_image" >/dev/null
trap 'docker --context default buildx rm "$builder" >/dev/null' EXIT
report_build_failure() {
  local kind="$1" log="$2"
  # 生ログは公開せず、Dockerfileの行番号と既知の失敗種別だけを出す。
  awk -v dockerfile="$kind" '
    match($0, "^" dockerfile "[.]Dockerfile:[0-9]+$") {
      sub(/^.*:/, "", $0)
      print "CDC_INFRA_BUILD_DOCKERFILE_LINE=" $0
    }
    match($0, /CDC_INFRA_RPM_STAGE=(prepare|signing-key|installed-version|package-signature|final-version|transaction|transaction-result)$/) {
      print substr($0, RSTART, RLENGTH)
    }
    match($0, /CDC_INFRA_RPM_INSTALLED=(java-25-openjdk(-headless|-crypto-adapter)?|krb5-libs)[|][0-9]+[|][0-9.]+-[0-9.]+fc[0-9]+[|]x86_64$/) {
      print substr($0, RSTART, RLENGTH)
    }
    {
      message = tolower($0)
      if (message ~ /checksum mismatch|unexpected checksum|invalid checksum/) causes["checksum"] = 1
      if (message ~ /certificate signed|x509:|tls handshake/) causes["tls"] = 1
      if (message ~ /unexpected status|failed to fetch|invalid response status/) causes["download"] = 1
      if (message ~ /connection reset|i\/o timeout|no such host|temporary failure/) causes["network"] = 1
      if (message ~ /failed dependencies|not an rpm package|public key not installed/) causes["rpm"] = 1
      if (message ~ /exit code: [0-9]+/) causes["command"] = 1
      if (message ~ /no space left on device/) causes["disk-space"] = 1
    }
    END { for (cause in causes) print "CDC_INFRA_BUILD_CAUSE=" cause }
  ' "$log" >&2
}
for kind in kafka connect; do
  # Dockerfileに記載した公式参照でビルドし、pushやregistry loginは使わない。
  tag=$(python3 scripts/cdc_infrastructure_images.py local-tag "$kind" archive)
  archive="$out/$kind.tar"
  if ! docker --context default buildx build --builder "$builder" --platform linux/amd64 \
    --progress=plain --provenance=false --sbom=false --no-cache --pull \
    --output "type=oci,compression=gzip,name=$tag,dest=$archive" \
    --file "infra/cdc-infrastructure/$kind.Dockerfile" infra/cdc-infrastructure > "$out/build.log" 2>&1; then
    printf 'CDC_INFRA_BUILD_FAIL=%s\n' "$kind" >&2
    report_build_failure "$kind" "$out/build.log"
    exit 1
  fi
  rm -- "$out/build.log"
  hash=$(sha256sum -- "$archive")
  verify_options=()
  if [[ "$kind" == connect ]]; then
    # タグの照合からビルドまでに別のレイヤーへ切り替わった場合は停止する。
    verify_options+=(--source-receipt "$out/connect-source.json")
  fi
  python3 scripts/cdc_infrastructure_images.py archive-info "$archive" --sha256 "${hash%% *}" \
    "${verify_options[@]}" \
    > "$out/$kind.json"
  if ! docker --context default image load --input "$archive" >/dev/null 2>&1; then
    printf '%s\n' 'CDC_INFRA_OCI_LOAD_FAILED_CONTAINERD_REQUIRED' >&2
    exit 1
  fi
  config=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["config"])' "$out/$kind.json")
  manifest=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifest"])' "$out/$kind.json")
  if ! python3 scripts/cdc_infrastructure_images.py inspect-local "$tag" --manifest "$manifest"; then
    printf 'CDC_INFRA_LOADED_MANIFEST_MISMATCH=%s\n' "$kind" >&2
    exit 1
  fi
  # 復元した最終イメージを、外部に接続せずに調べる。
  if [[ "$kind" == kafka ]]; then
    docker --context default run --rm -i --pull never --network none \
      --entrypoint /bin/sh "$tag" -s < tests/integration/sqlserver/verify-kafka-apk.sh
  else
    docker --context default run --rm --pull never --network none \
      --entrypoint /bin/sh "$tag" -ec '
        test "$(id -un)" = kafka
        test -d /kafka/connect/debezium-connector-sqlserver
        test ! -e /kafka/connect/debezium-connector-oracle
        test ! -e /kafka/external_libs/apicurio'
  fi
  # 出力は上流由来バイトのハッシュだけ。tagはこのrunnerだけの参照。
  printf 'CDC_INFRA_ARCHIVE_%s=' "$kind"
  cat -- "$out/$kind.json"
  ci_tag=$(python3 scripts/cdc_infrastructure_images.py local-tag "$kind" ci --config "$config")
  docker --context default image tag "$tag" "$ci_tag"
done
