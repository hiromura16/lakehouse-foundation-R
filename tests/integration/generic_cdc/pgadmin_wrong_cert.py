"""同じIP SANの別証明書を、隔離ブラウザーが拒否するための合成server。"""

import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def serve(stage: Path) -> None:
    """IPv4 loopback以外には公開せず、TLS検証を通ったHTTPだけ記録。"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            (stage / "wrong-cert-http-reached").touch(mode=0o600)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_args):
            """URIや接続元を出力しない。"""

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(
        stage / "pgadmin-wrong.cert", stage / "pgadmin-wrong.key"
    )

    class LoopbackTLS(HTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(5)
            try:
                return context.wrap_socket(
                    connection, server_side=True
                ), address
            except OSError:
                connection.close()
                raise

        def handle_error(self, _request, _address):
            """例外本文や到達元を表示しない。"""

    with LoopbackTLS(("127.0.0.1", 0), Handler) as server:
        server.timeout = 1
        print(f"127.0.0.1:{server.server_address[1]}", flush=True)
        until = time.monotonic() + 360
        while time.monotonic() < until:
            server.handle_request()


if __name__ == "__main__":
    try:
        serve(Path(sys.argv[1]))
    except Exception:
        print("FIXTURE_PGADMIN_WRONG_CERT_SERVER_FAILED", file=sys.stderr)
        raise SystemExit(1) from None
