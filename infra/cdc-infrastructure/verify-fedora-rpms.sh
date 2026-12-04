#!/bin/sh
# 公式の4 RPMだけを適用し、依存解決による追加・削除を認めない。
set -eu
export LC_ALL=C

case "${1-}" in
  apply|check) ;;
  *) exit 2 ;;
esac
mode=$1
test "$(uname -m)" = x86_64
work=$(mktemp -d)
stage=prepare
report_and_clean() {
  status=$?
  if [ "$status" -ne 0 ]; then
    printf 'CDC_INFRA_RPM_STAGE=%s\n' "$stage" >&2
  fi
  rm -rf "$work"
}
trap report_and_clean EXIT
fmt='%{NAME}|%{EPOCHNUM}|%{VERSION}-%{RELEASE}|%{ARCH}\n'

cat > "$work/packages" <<'PACKAGES'
java-25-openjdk|1|25.0.5.0.8-3.1.fc44|25.0.5.1.2-1.1.fc44
java-25-openjdk-crypto-adapter|1|25.0.5.0.8-3.1.fc44|25.0.5.1.2-1.1.fc44
java-25-openjdk-headless|1|25.0.5.0.8-3.1.fc44|25.0.5.1.2-1.1.fc44
krb5-libs|0|1.22.2-4.fc44|1.22.3-1.fc44
PACKAGES

if [ "$mode" = apply ]; then
  stage='signing-key'
  test "$(id -u)" = 0
  input=$2
  key=/usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-44-primary
  sha=93642aec521a1e5e96dd715f7ae0ec0850ebc9de09a94ce03cae5263f26cc18a
  fingerprint=36f612dcf27f7d1a48a835e4dbfcf71c6d9f90a6
  printf '%s  %s\n' "$sha" "$key" | sha256sum --check
  mkdir "$work/keyring"
  rpmkeys --dbpath "$work/keyring" --import "$key"
  # 専用鍵DBを使い、既存の信頼設定を増やさない。
  rpmkeys --dbpath "$work/keyring" --list > "$work/key-list"
  test "$(cut -d ' ' -f1 "$work/key-list")" = "$fingerprint"
  rpm -qa --queryformat "$fmt" > "$work/before"
fi

set --
while IFS='|' read -r name epoch previous next; do
  old="$name|$epoch|$previous|x86_64"
  new="$name|$epoch|$next|x86_64"
  case "$mode" in
    apply)
      stage='installed-version'
      installed=$(rpm -q --queryformat "$fmt" "$name")
      if [ "$installed" != "$old" ] && [ "$installed" != "$new" ]; then
        # 対象は公開イメージの既知パッケージ。失敗後の照合にRPMの版を使う。
        printf 'CDC_INFRA_RPM_INSTALLED=%s\n' "$installed" >&2
        exit 1
      fi
      stage='package-signature'
      rpmfile="$input/$name-$next.x86_64.rpm"
      test "$(rpm -qp --queryformat "$fmt" "$rpmfile")" = "$new"
      rpmkeys --dbpath "$work/keyring" --checksig --verbose "$rpmfile" > "$work/signature"
      grep -Fiq "key fingerprint: $fingerprint: OK" "$work/signature"
      printf '%s\n' "$installed" >> "$work/before-update"
      printf '%s\n' "$new" >> "$work/new"
      set -- "$@" "$rpmfile"
      ;;
    check)
      stage='final-version'
      test "$(rpm -q --queryformat "$fmt" "$name")" = "$new"
      ;;
  esac
done < "$work/packages"

if [ "$mode" = apply ]; then
  test "$#" = 4
  stage='transaction'
  # 公式イメージが同じ修正版を含む場合も、署名済みの同一版を適用する。
  # 許可した旧版か修正版かを照合済みなので、降格や他パッケージの更新は不要。
  rpm -U --replacepkgs --test "$@"
  rpm -U --replacepkgs "$@"
  # 照合した4件を修正版に置き換えたときの一覧と、実行後の一覧を比較する。
  stage='transaction-result'
  grep -Fvx -f "$work/before-update" "$work/before" > "$work/expected-unsorted"
  cat "$work/new" >> "$work/expected-unsorted"
  sort "$work/expected-unsorted" > "$work/expected"
  rpm -qa --queryformat "$fmt" > "$work/after"
  sort "$work/after" > "$work/actual"
  actual=$(sha256sum "$work/actual")
  expected=$(sha256sum "$work/expected")
  test "${actual%% *}" = "${expected%% *}"
fi

printf '%s\n' CDC_INFRA_FEDORA_RPMS_EXACT
