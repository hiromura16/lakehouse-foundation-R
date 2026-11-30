#!/bin/sh
# Alpineのインストール済み台帳を機械可読形式で照合する。
set -eu

for requirement in brotli-libs:1.2.1-r0 libexpat:2.10.0-r0; do
  package=${requirement%:*}
  minimum=${requirement#*:}
  # apk-tools 3の「info -v <name>」は説明を返すため使わない。
  # --manifestはインストール済みの「パッケージ名 版」だけを返す。
  if ! installed=$(apk list --manifest "$package") ||
    ! actual=$(printf '%s\n' "$installed" | awk -v name="$package" '
    $1 == name && NF == 2 { count++; version = $2 }
    END { if (count != 1) exit 1; print version }
  '); then
    printf 'KAFKA_APK_MANIFEST_INVALID=%s\n' "$package" >&2
    exit 1
  fi
  case "$(apk version -t "$actual" "$minimum")" in
    "="|">") ;;
    *)
      printf 'KAFKA_APK_MINIMUM_NOT_MET=%s (%s < %s)\n' "$package" "$actual" "$minimum" >&2
      exit 1
      ;;
  esac
  printf '%s=%s\n' "$package" "$actual"
done
