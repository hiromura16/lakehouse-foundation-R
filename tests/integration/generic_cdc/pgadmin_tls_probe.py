"""合成pgAdmin自身の内部IPv4で、Gunicornの固定TLSが準備できたか測る。"""

import ipaddress
import socket
import ssl
import sys
import time
from pathlib import Path

_CERT = Path("/certs/server.cert")
_PEER = "cdc-control-pgadmin"
_PORT = 8443
_PIN_NAME = "127.0.0.1"
_LISTENER_WAIT = 60
_CONNECT_TIMEOUT = 3
# Gunicorn のリスナーが先に開いても、ワーカーの起動完了まで待つ。
_HANDSHAKE_TIMEOUT = 15


class ProbeFailed(RuntimeError):
    """ログに出せる固定理由と合成TCP接続拒否の件数だけを持つ。"""

    def __init__(self, code: str, refused: int = 0) -> None:
        super().__init__(code)
        self.refused = refused


def tls_pin(path: Path):
    """サーバーと同じ1枚を使い、既存のクライアントTLS検査を緩めない。"""
    try:
        cert = path.read_text(encoding="ascii")
        if len(cert) > 65536 or cert.count("-----BEGIN CERTIFICATE-----") != 1:
            raise ValueError
        der = ssl.PEM_cert_to_DER_cert(cert)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=cert)
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    except (OSError, ValueError):
        raise ProbeFailed("CERT_FILE_UNVERIFIED") from None
    return ctx, der


def destination() -> str:
    """内部サービス名だけから、一つのIPv4接続先を得る。"""
    try:
        candidates = {
            result[4][0]
            for result in socket.getaddrinfo(
                _PEER, _PORT, family=socket.AF_INET, type=socket.SOCK_STREAM
            )
        }
    except OSError:
        raise ProbeFailed("INTERNAL_DNS_UNVERIFIED") from None
    if len(candidates) != 1:
        raise ProbeFailed("INTERNAL_DNS_UNVERIFIED")
    ip = ipaddress.IPv4Address(candidates.pop())
    if not ip.is_private or ip.is_loopback or ip.is_link_local:
        raise ProbeFailed("INTERNAL_DNS_UNVERIFIED")
    return str(ip)


def prove(address: str, ctx, expected: bytes, *, deadline: float) -> int:
    """最初のTCP拒否だけを待ち、TLS拒否や検証失敗はその場で停止。"""
    refused = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProbeFailed("TCP_LISTENER_NOT_READY", refused)
        try:
            sock = socket.create_connection(
                (address, _PORT), timeout=min(_CONNECT_TIMEOUT, remaining)
            )
        except ConnectionRefusedError:
            refused += 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeFailed("TCP_LISTENER_NOT_READY", refused) from None
            time.sleep(min(1, remaining))
            continue
        except OSError:
            raise ProbeFailed("INTERNAL_TCP_FAILED", refused) from None
        break
    with sock:
        try:
            sock.settimeout(_HANDSHAKE_TIMEOUT)
            with ctx.wrap_socket(sock, server_hostname=_PIN_NAME) as tls:
                actual = tls.getpeercert(binary_form=True)
        except ssl.SSLCertVerificationError:
            raise ProbeFailed("CERT_IDENTITY_UNVERIFIED", refused) from None
        except TimeoutError:
            raise ProbeFailed("TLS_HANDSHAKE_TIMEOUT", refused) from None
        except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
            raise ProbeFailed("TLS_HANDSHAKE_PEER_CLOSED", refused) from None
        except ConnectionResetError:
            raise ProbeFailed("TLS_HANDSHAKE_TCP_RESET", refused) from None
        except ssl.SSLError:
            raise ProbeFailed("TLS_HANDSHAKE_PROTOCOL", refused) from None
        except OSError:
            raise ProbeFailed("TLS_HANDSHAKE_UNVERIFIED", refused) from None
    if actual != expected:
        raise ProbeFailed("CERT_IDENTITY_UNVERIFIED", refused)
    return refused


def main() -> int:
    """実TLSの準備だけを確認し、HTTP・ロール・ブラウザー検査は後段。"""
    try:
        ctx, expected = tls_pin(_CERT)
        refused = prove(
            destination(),
            ctx,
            expected,
            deadline=time.monotonic() + _LISTENER_WAIT,
        )
    except ProbeFailed as error:
        print(f"GENERIC_CDC_PGADMIN_INTERNAL_TLS={error}", file=sys.stderr)
        print(
            f"GENERIC_CDC_PGADMIN_INTERNAL_TCP_REFUSALS={error.refused}",
            file=sys.stderr,
        )
        return 1
    except Exception:
        print("GENERIC_CDC_PGADMIN_INTERNAL_TLS=UNDETERMINED", file=sys.stderr)
        return 1
    print(f"GENERIC_CDC_PGADMIN_INTERNAL_TCP_REFUSALS={refused}")
    print("GENERIC_CDC_PGADMIN_INTERNAL_TLS=VERIFIED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
