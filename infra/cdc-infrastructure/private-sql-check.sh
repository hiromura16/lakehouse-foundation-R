#!/bin/sh
# わたされる引数はモードとコンテナ内の固定マウント先だけ。
# 内部のコマンド標準出力・標準エラーはDocker execに返さない。
set +x
set -eu
exec 2>/dev/null
unset trust_password output
LC_ALL=C
export LC_ALL
[ "$#" -eq 3 ] || exit 24
mode=$1
properties=$2
truststore=$3
[ "$(id -u)" = 1001 ] || exit 24
case "$mode" in
    poc|verified) ;;
    *) exit 24 ;;
esac
command -v awk >/dev/null 2>&1 || exit 24
command -v wc >/dev/null 2>&1 || exit 24
size=$(wc -c 2>/dev/null <"$properties") || exit 21
[ "$size" -le 16384 ] || exit 21

# truststore用の秘密はこのプロセス内だけの非export変数に格納する。
# awkの標準出力はコマンド置換へつなぎ、診断行・値は外に出さない。
if trust_password=$(
    awk -v mode="$mode" '
        function bad() { failed = 1; exit 21 }
        {
            sub(/\r$/, "")
            if ($0 ~ /^[[:space:]]*([#!]|$)/) next
            separator = index($0, "=")
            key = substr($0, 1, separator - 1)
            value = substr($0, separator + 1)
            if (!separator || seen[key]++ || value !~ /[^[:space:]]/ ||
                index(value, sprintf("%c", 0)) > 0) bad()
            if (key != "user" && key != "password" &&
                (key != "truststorePassword" || mode != "verified")) bad()
            slashes = 0
            for (i = length(value); i && substr(value, i, 1) == "\\"; i--)
                slashes++
            if (slashes % 2) bad()
            if (key == "truststorePassword") trust = value
        }
        END {
            if (failed || !seen["user"] || !seen["password"] ||
                (mode == "verified" && !seen["truststorePassword"])) bad()
            if (mode == "verified") {
                if (length(trust) > 1024 || trust !~ /^[!-~]+$/ ||
                    index(trust, "\\") > 0) exit 22
                printf "%s", trust
            }
        }
    ' "$properties" 2>/dev/null
); then
    :
else
    result=$?
    [ "$result" -ne 22 ] || exit 22
    exit 21
fi

[ "$mode" = verified ] || exit 0
command -v od >/dev/null 2>&1 || exit 24
command -v keytool >/dev/null 2>&1 || exit 24
# DER PFXの外側を検査する。version=3、authSafe、末尾のMacDataが必須。
# MAC自体の認証と証明書の抽出は、直後の同一JREのkeytoolに委ねる。
# 入力は最大4 MiB。配列には1行分のバイトだけを保つ。
od -An -v -tu1 -N 4194305 "$truststore" 2>/dev/null |
    awk '
        function bad() { failed = 1; exit 23 }
        function element(size,    end) {
            end = pos + size
            if (!size || end > 4194304) bad()
            if (stage == 0) {
                outer = end
                stage = 1
            } else if (stage == 1) {
                if (size != 1) bad()
                stage = 2
            } else if (stage == 3) {
                if (end >= outer) bad()
                skip = end
                stage = 4
            } else if (stage == 4) {
                if (end != outer) bad()
                skip = end
                stage = 5
            } else bad()
            part = 0
        }
        {
            for (i = 1; i <= NF; i++) {
                octet = $i + 0
                pos++
                if (pos <= skip) continue
                if (stage == 5) bad()
                if (stage == 2) {
                    if (octet != 3) bad()
                    stage = 3
                    continue
                }
                if (part == 0) {
                    if (octet != (stage == 1 ? 2 : 48)) bad()
                    part = 1
                } else if (part == 1) {
                    if (octet < 128) element(octet)
                    else {
                        remain = octet - 128
                        if (!remain || remain > 4) bad()
                        length_value = 0
                        part = 2
                    }
                } else {
                    if (!length_value && !octet) bad()
                    length_value = 256 * length_value + octet
                    if (!--remain) {
                        if (length_value < 128) bad()
                        element(length_value)
                    }
                }
            }
        }
        END {
            if (failed || stage != 5 || pos != outer) exit 23
        }
    ' >/dev/null 2>&1 || exit 23

# -storepass:fileの標準入力からのみ渡す。値を環境・実引数に移さない。
# 証明書もDocker execには返さない。PEMマーカーの有無だけ内部で判定する。
output=$(
    printf '%s\n' "$trust_password" |
        keytool -list -rfc -storetype PKCS12 -keystore "$truststore" \
            -storepass:file /dev/stdin 2>&1
) || exit 23
printf '%s\n' "$output" | awk '
    { sub(/\r$/, "") }
    /^-----BEGIN CERTIFICATE-----$/ { opened = 1; body = 0; next }
    opened && /^[A-Za-z0-9+\/=]+$/ { body = 1; next }
    opened && body && /^-----END CERTIFICATE-----$/ { found = 1 }
    { opened = 0 }
    END { exit !found }
' >/dev/null 2>&1 || exit 23
