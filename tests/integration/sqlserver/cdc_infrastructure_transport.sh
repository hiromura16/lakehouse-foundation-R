#!/usr/bin/env bash
# 秘密鍵は復号にだけ使い、公開Actions artifactには暗号文1ファイルだけを渡す。
set -Eeuo pipefail
set +x
identity_value="${CDC_INFRA_OCI_AGE_IDENTITY:-}"
unset CDC_INFRA_OCI_AGE_IDENTITY
umask 077
repository="${GITHUB_REPOSITORY:-}"
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ||
  "${RUNNER_OS:-}" != Linux || "${RUNNER_ARCH:-}" != X64 ||
  "${repository,,}" != hiromura16/lakehouse-foundation-r ||
  ! "${GITHUB_RUN_ID:-}" =~ ^[1-9][0-9]*$ ||
  ! "${GITHUB_RUN_ATTEMPT:-}" =~ ^[1-9][0-9]*$ ||
  "$(uname -m)" != x86_64 ]]; then
  echo CDC_INFRA_HOSTED_AMD64_ONLY >&2
  exit 1
fi
recipient="${CDC_INFRA_OCI_AGE_RECIPIENT:-}"
if [[ ! "$recipient" =~ ^age1[023456789acdefghjklmnpqrstuvwxyz]{58}$ ]]; then
  echo CDC_INFRA_AGE_RECIPIENT_REQUIRED >&2
  exit 1
fi
age_bin="${CDC_INFRA_AGE_BIN:?}"
cipher="cdc-oci-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}.tar.age"
case "${1:-}" in
  seal)
    [[ ! -e "$RUNNER_TEMP/$cipher" ]]
    python3 -m tests.integration.sqlserver.cdc_infrastructure_handoff seal \
      "${CDC_INFRA_ARCHIVES_DIR:?}"
    tar -C "$CDC_INFRA_ARCHIVES_DIR" -cf - \
      handoff.json connect-source.json kafka.json kafka.tar connect.json connect.tar \
      | "$age_bin/age" -r "$recipient" -o "$RUNNER_TEMP/$cipher"
    ;;
  decrypt)
    if [[ ! "$identity_value" =~ ^AGE-SECRET-KEY-1[023456789ACDEFGHJKLMNPQRSTUVWXYZ]{58}$ ]]; then
      echo CDC_INFRA_AGE_IDENTITY_REQUIRED >&2
      exit 1
    fi
    # 秘密は引数、次のstepの環境、ログ、共有物へ出さない。
    scratch=$(mktemp -d "$RUNNER_TEMP/cdc-infra-age-open.XXXXXXXX")
    trap 'rm -rf -- "$scratch"' EXIT
    identity_file="$scratch/identity"
    printf '%s\n' "$identity_value" > "$identity_file"
    unset identity_value
    if [[ "$("$age_bin/age-keygen" -y "$identity_file" 2>/dev/null)" != "$recipient" ]]; then
      echo CDC_INFRA_AGE_IDENTITY_RECIPIENT_MISMATCH >&2
      exit 1
    fi
    # 全体の認証完了まではtarの解析を開始しない。
    if ! "$age_bin/age" -d -i "$identity_file" -o "$scratch/plain.tar" \
      "${CDC_INFRA_CIPHERTEXT_DIR:?}/$cipher" 2>/dev/null; then
      echo CDC_INFRA_AGE_AUTHENTICATED_DECRYPT_FAILED >&2
      exit 1
    fi
    rm -- "$identity_file"
    python3 -m tests.integration.sqlserver.cdc_infrastructure_handoff extract \
      "${CDC_INFRA_ARCHIVES_DIR:?}" --packed "$scratch/plain.tar"
    ;;
  *)
    echo CDC_INFRA_AGE_ACTION_UNKNOWN >&2
    exit 1
    ;;
esac
