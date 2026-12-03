#!/bin/sh
# 公開経路のホスト名を固定し、ブラウザーの別オリジンを許可しない。
set -eu
host=${DUCKDB_UI_BROWSER_HOST:-127.0.0.1}
bind=${DUCKDB_UI_BIND_IP:-127.0.0.1}
case "$host" in
    127.0.0.1) [ "$bind" = "$host" ] || exit 2 ;;
    *)
        # 一時 PoC は RFC 1918 の IPv4 だけ。DNS 名や外部 IP は選べない。
        printf '%s\n' "$host" | awk -F. '
            NF != 4 { exit 1 }
            { for (i=1; i<=4; i++) if ($i !~ /^(0|[1-9][0-9]*)$/ || $i > 255) exit 1 }
            $1 == 10 || ($1 == 172 && $2 >= 16 && $2 <= 31) || ($1 == 192 && $2 == 168) { ok=1 }
            END { if (!ok) exit 1 }
        ' || exit 2
        [ "$bind" = "$host" ] || [ "$bind" = 0.0.0.0 ] || exit 2
        [ "${DUCKDB_UI_ACCEPT_UNAUTHENTICATED_LAN:-}" = yes ] || exit 2
        [ "${DUCKDB_UI_LAN_ISOLATION_ATTESTED:-}" = yes ] || exit 2
        ;;
esac
if [ "${1:-}" = --check ] && [ "$#" -eq 1 ]; then
    printf 'bind=%s\nauthority=%s:18514\n' "$bind" "$host"
    exit 0
fi
[ "$#" -eq 0 ] || exit 2
host_regex=$(printf '%s' "$host" | sed 's/\./[.]/g')
sed -e "s/__UI_AUTHORITY__/$host:18514/g" -e "s/__UI_HOST_REGEX__/$host_regex/g" /etc/duckdb-ui.template >/tmp/nginx.conf
exec nginx -c /tmp/nginx.conf -g 'daemon off;'
