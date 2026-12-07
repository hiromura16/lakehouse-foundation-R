#!/usr/bin/env bash
# 固定したage公式バイナリだけを、Actionsの使い捨てrunnerに用意する。
set -Eeuo pipefail
umask 077
repository="${GITHUB_REPOSITORY:-}"
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ||
  "${RUNNER_OS:-}" != Linux || "${RUNNER_ARCH:-}" != X64 ||
  "${repository,,}" != hiromura16/lakehouse-foundation-r ||
  "$(uname -m)" != x86_64 ]]; then
  echo CDC_INFRA_HOSTED_AMD64_ONLY >&2
  exit 1
fi
tool=$(mktemp -d "${RUNNER_TEMP:?}/cdc-infra-age.XXXXXXXX")
asset=age-v1.4.0-linux-amd64.tar.gz
env -i "PATH=$PATH" curl --fail --location --retry 3 --silent --show-error \
  --proto '=https' --proto-redir '=https' --output "$tool/$asset" \
  "https://github.com/FiloSottile/age/releases/download/v1.4.0/$asset"
printf '%s  %s\n' \
  63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd "$tool/$asset" \
  | sha256sum --check --status
tar -xzf "$tool/$asset" -C "$tool" age/age age/age-keygen
rm -- "$tool/$asset"
printf 'CDC_INFRA_AGE_BIN=%s\n' "$tool/age" >> "${GITHUB_ENV:?}"
