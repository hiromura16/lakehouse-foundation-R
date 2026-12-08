"""LinuxローカルDocker専用。診断TLSを127.0.0.1へ一時中継する。"""

from __future__ import annotations

import argparse
import errno
import ipaddress
import json
import os
import re
import select
import signal
import socket
import socketserver
import ssl
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_SERVICE = "cdc-control-pgadmin"
_NETWORK = "cdc_control_admin"
_IMAGE = (
    "dpage/pgadmin4:9.19@sha256:"
    "3591b3d02910dcd817dec6fcaa681c278ba6966945283dd0ea0042731c330c83"
)
_SOCKET = "/run/docker.sock"
_TLS_PORT = 8443
_STARTUP_SECONDS = 20
_STARTUP_INTERVAL = 0.25
_IPV4_PRIVATE = tuple(
    ipaddress.ip_network(x)
    for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_HEX = re.compile(r"[0-9a-f]{64}")
_PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_CONTAINER_FIELDS = (
    ".Id",
    ".State.Running",
    ".State.StartedAt",
    ".Config.Image",
    'index .Config.Labels "com.docker.compose.project"',
    'index .Config.Labels "com.docker.compose.service"',
    ".HostConfig.PortBindings",
    ".NetworkSettings.Networks",
    ".HostConfig.PublishAllPorts",
    ".NetworkSettings.Ports",
)
_NETWORK_FIELDS = (
    ".Id",
    ".Driver",
    ".Scope",
    ".Internal",
    ".IPAM.Config",
    'index .Labels "com.docker.compose.project"',
    'index .Labels "com.docker.compose.network"',
)


class Boundary(RuntimeError):
    """外部の値や診断を含まない固定理由。"""


@dataclass(frozen=True)
class Peer:
    """再起動や付け替えを途中で追わない中継対象。"""

    container: str
    started: str
    network: str
    ip: str


def docker(*args, stopped=None, deadline=None):
    """ローカルUnixソケットだけに接続し、停止時は子も回収する。"""
    params = ("docker", "--host", "unix://" + _SOCKET, *args)
    try:
        if stopped is not None and stopped.is_set():
            raise Boundary("DOCKER_EVIDENCE_CANCELLED")
        with subprocess.Popen(
            params,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={
                name: os.environ[name]
                for name in ("PATH", "LANG")
                if name in os.environ
            },
        ) as child:
            process_deadline = time.monotonic() + 5
            if deadline is not None:
                process_deadline = min(deadline, process_deadline)
            try:
                while True:
                    if stopped is not None and stopped.is_set():
                        raise Boundary("DOCKER_EVIDENCE_CANCELLED")
                    remaining = process_deadline - time.monotonic()
                    if remaining <= 0:
                        raise Boundary("DOCKER_EVIDENCE_UNAVAILABLE")
                    try:
                        out, _ = child.communicate(timeout=min(0.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        pass
                if child.returncode != 0:
                    raise Boundary("DOCKER_EVIDENCE_UNAVAILABLE")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        if len(out) > 65536:
            raise Boundary("DOCKER_EVIDENCE_INVALID")
        return out.decode("utf-8", errors="strict")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise Boundary("DOCKER_EVIDENCE_UNAVAILABLE") from None


def _read_fields(kind, identity, fields, stopped, deadline):
    """inspect全出力ではなく必要な属性だけをJSONとして取得する。"""
    template = "\n".join("{{json (" + value + ")}}" for value in fields)
    response = docker(
        kind,
        "inspect",
        "--format",
        template,
        identity,
        stopped=stopped,
        deadline=deadline,
    )
    lines = response.splitlines()
    if len(lines) != len(fields):
        raise Boundary("DOCKER_EVIDENCE_INVALID")
    try:
        return [json.loads(line) for line in lines]
    except ValueError:
        raise Boundary("DOCKER_EVIDENCE_INVALID") from None


def resolve_peer(project, stopped=None, *, deadline=None):
    """Composeの所有を証明してから一台・一網・一宛先を選ぶ。"""
    if not isinstance(project, str) or not _PROJECT.fullmatch(project):
        raise Boundary("COMPOSE_PROJECT_INVALID")
    container = docker(
        "ps",
        "--no-trunc",
        "--filter",
        "status=running",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--filter",
        f"label=com.docker.compose.service={_SERVICE}",
        "--format",
        "{{.ID}}",
        stopped=stopped,
        deadline=deadline,
    ).strip()
    if not _HEX.fullmatch(container):
        raise Boundary("PGADMIN_CONTAINER_AMBIGUOUS")
    evidence = _read_fields(
        "container", container, _CONTAINER_FIELDS, stopped, deadline
    )
    cid, running, started, image, owner, service, ports, nets = evidence[:8]
    publish_all, actual_ports = evidence[8:]
    if (
        cid != container
        or running is not True
        or not isinstance(started, str)
        or not re.fullmatch(r"[0-9T:.\-]{20,40}Z", started)
        or image != _IMAGE
        or (owner, service) != (project, _SERVICE)
        or ports not in (None, {})
        or publish_all is not False
        or (
            actual_ports is not None
            and (
                not isinstance(actual_ports, dict)
                or any(
                    value not in (None, []) for value in actual_ports.values()
                )
            )
        )
        or not isinstance(nets, dict)
        or set(nets) != {project + "_" + _NETWORK}
    ):
        raise Boundary("PGADMIN_CONTAINER_BOUNDARY")
    details = next(iter(nets.values()))
    network = details.get("NetworkID") if isinstance(details, dict) else None
    if not isinstance(network, str) or not _HEX.fullmatch(network):
        raise Boundary("PGADMIN_NETWORK_BOUNDARY")
    nid, driver, scope, internal, pools, owner, role = _read_fields(
        "network", network, _NETWORK_FIELDS, stopped, deadline
    )
    if (
        (nid, driver, scope, internal) != (network, "bridge", "local", True)
        or internal is not True
        or (owner, role) != (project, _NETWORK)
        or not isinstance(pools, list)
        or not 0 < len(pools) <= 8
    ):
        raise Boundary("PGADMIN_NETWORK_BOUNDARY")
    try:
        addr = ipaddress.IPv4Address(details["IPAddress"])
        ranges = [ipaddress.ip_network(pool["Subnet"]) for pool in pools]
        gateways = {
            ipaddress.ip_address(item)
            for item in (
                details.get("Gateway"),
                *(p.get("Gateway") for p in pools),
            )
            if item not in (None, "")
        }
        if (
            addr in gateways
            or not any(
                addr in net
                and addr not in (net.network_address, net.broadcast_address)
                for net in ranges
                if net.version == 4
            )
            or not any(addr in net for net in _IPV4_PRIVATE)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise Boundary("PGADMIN_ADDRESS_BOUNDARY") from None
    return Peer(cid, started, network, str(addr))


def _load_tls(path):
    """起動時の単一証明書だけを固定し、稼働中の差替えを追わない。"""
    try:
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            meta = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_mode & 0o022
                or meta.st_uid not in (0, os.geteuid())
                or not 0 < meta.st_size <= 65536
            ):
                raise ValueError
            cert = f.read(65537)
        pem = cert.decode("ascii").strip()
        if pem.count("-----BEGIN CERTIFICATE-----") != 1:
            raise ValueError
        pinned = ssl.PEM_cert_to_DER_cert(pem)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=pem)
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        return ctx, pinned
    except (OSError, ValueError):
        raise Boundary("PGADMIN_TLS_CERT_FILE_UNVERIFIED") from None


def _verify_tls(peer, trust, *, timeout=3, deadline=None):
    """TCP到達性とTLSの検査を分離。TLS側の拒否は再試行しない。"""
    ctx, pinned = trust
    try:
        sock = socket.create_connection((peer.ip, _TLS_PORT), timeout=timeout)
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED:
            code = "PGADMIN_TLS_LISTENER_NOT_READY"
        elif isinstance(exc, TimeoutError) or exc.errno in (
            errno.EHOSTUNREACH,
            errno.ENETUNREACH,
            errno.ETIMEDOUT,
        ):
            code = "PGADMIN_HOST_ROUTE_UNREACHABLE"
        else:
            code = "PGADMIN_TCP_CONNECT_FAILED"
        raise Boundary(code) from None
    with sock:
        try:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Boundary("PGADMIN_TLS_UNVERIFIED")
                sock.settimeout(min(timeout, remaining))
            with ctx.wrap_socket(sock, server_hostname="127.0.0.1") as tls:
                if tls.getpeercert(binary_form=True) != pinned:
                    raise Boundary("PGADMIN_TLS_CERT_UNVERIFIED")
        except ssl.SSLCertVerificationError:
            raise Boundary("PGADMIN_TLS_CERT_UNVERIFIED") from None
        except (OSError, ValueError):
            raise Boundary("PGADMIN_TLS_UNVERIFIED") from None


def _await_tls(project, expected, trust, stopped):
    """起動時だけ、同じ相手のTCP接続拒否に限り短く再試行する。"""
    deadline = time.monotonic() + _STARTUP_SECONDS
    while not stopped.is_set():
        if resolve_peer(project, stopped, deadline=deadline) != expected:
            raise Boundary("PGADMIN_PEER_CHANGED")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Boundary("PGADMIN_TLS_LISTENER_NOT_READY")
        try:
            _verify_tls(
                expected, trust, timeout=min(3, remaining), deadline=deadline
            )
        except Boundary as exc:
            if str(exc) != "PGADMIN_TLS_LISTENER_NOT_READY":
                raise
            remaining = deadline - time.monotonic()
            # 次回の前に、期限が切れた接続拒否をそのまま報告する。
            if remaining <= _STARTUP_INTERVAL:
                raise
            stopped.wait(_STARTUP_INTERVAL)
            continue
        if time.monotonic() >= deadline:
            raise Boundary("PGADMIN_TLS_UNVERIFIED")
        if resolve_peer(project, stopped, deadline=deadline) != expected:
            raise Boundary("PGADMIN_PEER_CHANGED")
        return
    raise Boundary("DOCKER_EVIDENCE_CANCELLED")


def _transfer(left, right, stopped):
    """TLSを解かず、固定幅のバッファで双方向に転送する。"""
    inputs = {left: right, right: left}
    while inputs and not stopped.is_set():
        ready = select.select(list(inputs), [], [], 15)[0]
        if not ready:
            return
        for source in ready:
            dest = inputs[source]
            data = source.recv(16384)
            if data:
                dest.sendall(data)
            else:
                del inputs[source]
                dest.shutdown(socket.SHUT_WR)


class _Loopback(socketserver.ThreadingTCPServer):
    """起動時に把握した一宛先へだけ中継する。"""

    daemon_threads = False
    allow_reuse_address = False
    request_queue_size = 16

    def __init__(self, port, project, peer, stopped, tls_trust):
        self.project = project
        self.peer = peer
        self.tls_trust = tls_trust
        self.stopped = stopped
        self.slots = threading.BoundedSemaphore(12)
        self.active_lock = threading.Lock()
        self.active = set()
        super().__init__(("127.0.0.1", port), _Connection)
        self.timeout = 0.25

    def start_socket(self, current):
        """停止後の新規処理を拒み、終了時に解放するsocketを覚える。"""
        with self.active_lock:
            if self.stopped.is_set():
                return False
            self.active.add(current)
            return True

    def end_socket(self, current):
        """個々の接続が終了したら追跡対象から外す。"""
        with self.active_lock:
            self.active.discard(current)

    def server_close(self):
        """利用中socketを起こし、読み書きと子プロセスを終えて閉じる。"""
        self.stopped.set()
        with self.active_lock:
            for current in self.active:
                try:
                    current.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        super().server_close()

    def process_request(self, request, addr):
        """同時接続上限より多い処理スレッドを作らない。"""
        if self.stopped.is_set() or not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, addr)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, addr):
        """処理終了時はソケットと枠を解放する。"""
        try:
            super().process_request_thread(request, addr)
        finally:
            self.slots.release()

    def handle_error(self, request, addr):
        """SDK・TLS・アドレスの詳細をログへ出さない。"""
        return None


class _Connection(socketserver.BaseRequestHandler):
    """固定アドレスを再照合し、動いた場合は追従しない。"""

    def handle(self):
        server = self.server
        try:
            if self.client_address[0] != "127.0.0.1":
                return
            if not server.start_socket(self.request):
                return
            if resolve_peer(server.project, server.stopped) != server.peer:
                server.stopped.set()
                return
            _verify_tls(server.peer, server.tls_trust)
            if resolve_peer(server.project, server.stopped) != server.peer:
                server.stopped.set()
                return
            # 鍵やTLS終端は持たない。実際のセッションも利用者が証明書を
            # 検証する必要がある。この前置検査は別のTCP接続を使用する。
            with socket.create_connection(
                (server.peer.ip, _TLS_PORT), timeout=3
            ) as upstream:
                if not server.start_socket(upstream):
                    return
                try:
                    self.request.settimeout(3)
                    _transfer(self.request, upstream, server.stopped)
                finally:
                    server.end_socket(upstream)
        except Boundary:
            server.stopped.set()
        except OSError:
            return
        finally:
            server.end_socket(self.request)


def _verify_local_socket():
    """承認済みLinuxホスト自身の標準root管理ソケットに限定する。"""
    code = "LOCAL_LINUX_DOCKER_REQUIRED"
    try:
        if (
            sys.platform != "linux"
            or "microsoft" in os.uname().release.lower()
        ):
            raise Boundary(code)
        root = os.lstat("/")
        run = os.lstat("/run")
        control = os.lstat(_SOCKET)
        if (
            any(
                not stat.S_ISDIR(item.st_mode)
                or item.st_uid != 0
                or item.st_mode & 0o022
                for item in (root, run)
            )
            or not stat.S_ISSOCK(control.st_mode)
            or control.st_uid != 0
        ):
            raise Boundary(code)
    except OSError:
        raise Boundary(code) from None


def main():
    """既存カードを開放せず、期限付きローカル診断を起動する。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument(
        "--tls-cert",
        required=True,
        type=Path,
        help=(
            "pgAdminサーバー証明書単体。SANに127.0.0.1が必要。"
            "利用側もTLS検証を無効にしない"
        ),
    )
    parser.add_argument(
        "--port",
        default=18443,
        type=int,
        help="0は空いているループバックportだけを選択",
    )
    parser.add_argument("--seconds", default=600, type=int)
    args = parser.parse_args()
    try:
        _verify_local_socket()
        if not (args.port == 0 or 1024 <= args.port <= 65535):
            raise Boundary("LOCAL_BIND_PORT_INVALID")
        if not 1 <= args.seconds <= 900:
            raise Boundary("LOCAL_LIFETIME_INVALID")
        stopped = threading.Event()
        terminated = threading.Event()

        def signal_stop(_signum, _frame):
            terminated.set()
            stopped.set()

        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, signal_stop)
        peer = resolve_peer(args.project, stopped)
        tls_trust = _load_tls(args.tls_cert)
        _await_tls(args.project, peer, tls_trust, stopped)
        with _Loopback(
            args.port, args.project, peer, stopped, tls_trust
        ) as relay:
            print(
                f"CDC_PGADMIN_LOOPBACK_READY=127.0.0.1:"
                f"{relay.server_address[1]}",
                flush=True,
            )
            deadline = time.monotonic() + args.seconds
            while not stopped.is_set() and time.monotonic() < deadline:
                relay.handle_request()
            peer_failed = stopped.is_set() and not terminated.is_set()
        if peer_failed:
            raise Boundary("PGADMIN_PEER_CHANGED")
    except Boundary as error:
        if "terminated" in locals() and terminated.is_set():
            return 0
        print("CDC_PGADMIN_LOOPBACK_STOP=" + str(error), file=sys.stderr)
        return 1
    except Exception:
        print("CDC_PGADMIN_LOOPBACK_STOP=LOCAL_RELAY_FAILED", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
