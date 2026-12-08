"""ホストRelayの固定境界を合成Docker証跡とループバックで検証する。"""

import errno
import ipaddress
import json
import socket
import ssl
import stat
import subprocess
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts import cdc_pgadmin_loopback as relay

_PROJECT = "generic-cdc-test"
_TEST_BRIDGE = ipaddress.IPv4Network((0x0AF80100, 26))
_IP = str(_TEST_BRIDGE.network_address + 4)
_CID = "a" * 64
_NID = "b" * 64
_STARTED = "2026-12-08T08:52:18.183191300Z"


class TestPgAdminLoopback(unittest.TestCase):
    """単一の診断網・service以外には転送しない。"""

    def setUp(self):
        self.c = [
            _CID,
            True,
            _STARTED,
            relay._IMAGE,
            _PROJECT,
            relay._SERVICE,
            {},
            {
                _PROJECT + "_" + relay._NETWORK: {
                    "IPAddress": _IP,
                    "NetworkID": _NID,
                }
            },
        ]
        self.c.extend([False, {"8443/tcp": None}])
        self.n = [
            _NID,
            "bridge",
            "local",
            True,
            [{"Subnet": str(_TEST_BRIDGE)}],
            _PROJECT,
            relay._NETWORK,
        ]

    def resolve(self, ps=_CID):
        with (
            patch.object(relay, "docker", return_value=ps) as dock,
            patch.object(relay, "_read_fields", side_effect=(self.c, self.n)),
        ):
            answer = relay.resolve_peer(_PROJECT)
        self.assertIn(
            "label=com.docker.compose.project=" + _PROJECT, dock.call_args.args
        )
        return answer

    def test_exact_service_fixed_network_and_private_peer(self):
        self.assertEqual(self.resolve(), relay.Peer(_CID, _STARTED, _NID, _IP))

    def test_wrong_project_and_duplicate_or_bad_container_rejected(self):
        with self.assertRaisesRegex(relay.Boundary, "COMPOSE_PROJECT_INVALID"):
            relay.resolve_peer("bad!project")
        for ps in ("", _CID + "\n" + _CID, "-evil"):
            with self.subTest(ps=ps):
                with self.assertRaisesRegex(relay.Boundary, "AMBIGUOUS"):
                    self.resolve(ps)

    def test_opt_out_or_wrong_image_and_extra_attachment_rejected(self):
        for offset, value in (
            (3, "wrong"),
            (4, "other"),
            (6, {"8443/tcp": []}),
            (7, {**self.c[7], "extra": dict()}),
            (8, True),
            (9, {"8443/tcp": [{"HostIp": "127.0.0.1", "HostPort": "99"}]}),
        ):
            with self.subTest(offset=offset):
                old, self.c[offset] = self.c[offset], value
                with self.assertRaisesRegex(
                    relay.Boundary, "CONTAINER_BOUNDARY"
                ):
                    self.resolve()
                self.c[offset] = old

    def test_public_outside_and_noninternal_bridge_rejected(self):
        for sample in (
            ipaddress.IPv4Address(0xC0000207),  # RFC 5737 TEST-NET-1
            _TEST_BRIDGE.network_address + 260,
            _TEST_BRIDGE.network_address,
        ):
            address = str(sample)
            with self.subTest(address=address):
                details = next(iter(self.c[7].values()))
                details["IPAddress"] = address
                with self.assertRaisesRegex(
                    relay.Boundary, "ADDRESS_BOUNDARY"
                ):
                    self.resolve()
        self.n[3] = False
        with self.assertRaisesRegex(relay.Boundary, "NETWORK_BOUNDARY"):
            self.resolve()

    def test_real_local_bind_and_peer_change_never_contacts_target(self):
        stop = threading.Event()
        original = self.resolve()
        with (
            relay._Loopback(0, _PROJECT, original, stop, object()) as server,
            patch.object(relay, "resolve_peer", return_value=None),
            patch.object(socket, "create_connection") as outbound,
        ):
            self.assertEqual(server.server_address[0], "127.0.0.1")
            self.assertGreater(server.server_address[1], 0)
            with socket.socket() as client:
                client.settimeout(2)
                client.connect(server.server_address)
                server.handle_request()
                self.assertTrue(stop.wait(2))
            outbound.assert_not_called()

    def test_tls_records_transferred_unchanged_both_ways(self):
        a, left = socket.socketpair()
        right, b = socket.socketpair()
        with a, left, right, b:
            for item in (a, b, left, right):
                item.settimeout(2)
            thread = threading.Thread(
                target=relay._transfer,
                args=(left, right, threading.Event()),
                daemon=True,
            )
            thread.start()
            payload = b"\x16\x03\x03\x00\x02\x01\x02"
            a.sendall(payload)
            self.assertEqual(b.recv(len(payload)), payload)
            b.sendall(payload)
            self.assertEqual(a.recv(len(payload)), payload)
            a.shutdown(socket.SHUT_WR)
            b.shutdown(socket.SHUT_WR)
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def test_context_exit_releases_active_socket_and_listener(self):
        stop = threading.Event()
        ready = threading.Event()
        upstream, upstream_peer = socket.socketpair()
        original = self.resolve()

        def forwarding(left, right, cancelled):
            ready.set()
            relay_transfer(left, right, cancelled)

        relay_transfer = relay._transfer
        with upstream_peer, socket.socket() as client:
            client.settimeout(2)
            with (
                relay._Loopback(
                    0, _PROJECT, original, stop, object()
                ) as server,
                patch.object(relay, "resolve_peer", return_value=original),
                patch.object(relay, "_verify_tls"),
                patch.object(
                    socket, "create_connection", return_value=upstream
                ),
                patch.object(relay, "_transfer", side_effect=forwarding),
            ):
                address = server.server_address
                client.connect(address)
                server.handle_request()
                self.assertTrue(ready.wait(2))
            self.assertTrue(stop.is_set())
            self.assertEqual(client.recv(1), b"")
            upstream_peer.settimeout(2)
            self.assertEqual(upstream_peer.recv(1), b"")
            self.assertEqual(server.socket.fileno(), -1)

    def test_cancellation_kills_and_reaps_docker_inspect(self):
        stop = threading.Event()
        child = MagicMock()
        child.__enter__.return_value = child
        child.poll.return_value = None

        def begin(timeout):
            self.assertLessEqual(timeout, 0.2)
            stop.set()
            raise subprocess.TimeoutExpired("synthetic", timeout)

        child.communicate.side_effect = begin
        with (
            patch.object(relay.subprocess, "Popen", return_value=child),
            self.assertRaisesRegex(relay.Boundary, "EVIDENCE_CANCELLED"),
        ):
            relay.docker("ps", stopped=stop)
        child.kill.assert_called_once_with()
        child.wait.assert_called_once_with()

    def test_bridge_gateway_never_serves_as_pgadmin(self):
        details = next(iter(self.c[7].values()))
        details["Gateway"] = _IP
        with self.assertRaisesRegex(relay.Boundary, "ADDRESS_BOUNDARY"):
            self.resolve()
        details["Gateway"] = ""
        self.n[4][0]["Gateway"] = _IP
        with self.assertRaisesRegex(relay.Boundary, "ADDRESS_BOUNDARY"):
            self.resolve()

    def test_local_root_managed_socket_rejects_symlink_and_wrong_owner(self):
        root_dir = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        approved = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0)
        with patch.object(
            relay.os, "lstat", side_effect=[root_dir, root_dir, approved]
        ) as verify:
            relay._verify_local_socket()
        self.assertEqual(verify.call_args.args, ("/run/docker.sock",))
        for bad in (
            SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=0),
            SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=1000),
        ):
            with (
                patch.object(
                    relay.os, "lstat", side_effect=[root_dir, root_dir, bad]
                ),
                self.assertRaisesRegex(relay.Boundary, "LOCAL_LINUX"),
            ):
                relay._verify_local_socket()

    def test_peer_change_after_cert_probe_never_opens_forward_socket(self):
        stop = threading.Event()
        original = self.resolve()
        trust = object()
        with (
            relay._Loopback(0, _PROJECT, original, stop, trust) as server,
            patch.object(relay, "resolve_peer", side_effect=[original, None]),
            patch.object(relay, "_verify_tls") as tls,
            patch.object(socket, "create_connection") as opening,
            socket.socket() as client,
        ):
            client.connect(server.server_address)
            server.handle_request()
            self.assertTrue(stop.wait(2))
            tls.assert_called_once_with(original, trust)
            opening.assert_not_called()

    def test_tls_categorizes_transport_certificate_and_handshake(self):
        peer = self.resolve()
        context = MagicMock()
        trust = context, b"pinned"
        for fault, code in (
            (
                ConnectionRefusedError(errno.ECONNREFUSED, "no"),
                "PGADMIN_TLS_LISTENER_NOT_READY",
            ),
            (
                OSError(errno.ENETUNREACH, "no"),
                "PGADMIN_HOST_ROUTE_UNREACHABLE",
            ),
            (TimeoutError("no"), "PGADMIN_HOST_ROUTE_UNREACHABLE"),
            (OSError(errno.EACCES, "no"), "PGADMIN_TCP_CONNECT_FAILED"),
        ):
            with (
                self.subTest(code=code),
                patch.object(socket, "create_connection", side_effect=fault),
                self.assertRaisesRegex(relay.Boundary, "^" + code + "$"),
            ):
                relay._verify_tls(peer, trust)
        context.wrap_socket.assert_not_called()
        for fault, code in (
            (
                ssl.SSLCertVerificationError("wrong cert"),
                "PGADMIN_TLS_CERT_UNVERIFIED",
            ),
            (
                ConnectionRefusedError(errno.ECONNREFUSED, "inside TLS"),
                "PGADMIN_TLS_UNVERIFIED",
            ),
        ):
            context.wrap_socket.side_effect = fault
            with (
                self.subTest(code=code),
                patch.object(socket, "create_connection"),
                self.assertRaisesRegex(relay.Boundary, "^" + code + "$"),
            ):
                relay._verify_tls(peer, trust)

    def test_only_refused_startup_is_retried_after_fresh_evidence(self):
        peer = self.resolve()
        stop = MagicMock()
        stop.is_set.return_value = False
        trust = object()
        events = []

        def observe(*_, **kwargs):
            self.assertIn("deadline", kwargs)
            events.append("identity")
            return peer

        def verify(actual, supplied, **kwargs):
            self.assertEqual(actual, peer)
            self.assertIs(supplied, trust)
            self.assertIn("deadline", kwargs)
            self.assertTrue(0 < kwargs["timeout"] <= 3)
            events.append("tls")
            if events.count("tls") == 1:
                raise relay.Boundary("PGADMIN_TLS_LISTENER_NOT_READY")

        with (
            patch.object(relay, "resolve_peer", side_effect=observe),
            patch.object(relay, "_verify_tls", side_effect=verify),
        ):
            relay._await_tls(_PROJECT, peer, trust, stop)
        self.assertEqual(
            events, ["identity", "tls", "identity", "tls", "identity"]
        )
        stop.wait.assert_called_once_with(relay._STARTUP_INTERVAL)

    def test_startup_never_retries_mismatch_or_unreachable(self):
        peer = self.resolve()
        stop = MagicMock()
        stop.is_set.return_value = False
        for code in (
            "PGADMIN_TLS_CERT_UNVERIFIED",
            "PGADMIN_TLS_UNVERIFIED",
            "PGADMIN_HOST_ROUTE_UNREACHABLE",
        ):
            with (
                self.subTest(code=code),
                patch.object(relay, "resolve_peer", return_value=peer),
                patch.object(
                    relay, "_verify_tls", side_effect=relay.Boundary(code)
                ) as verify,
                self.assertRaisesRegex(relay.Boundary, "^" + code + "$"),
            ):
                relay._await_tls(_PROJECT, peer, object(), stop)
                verify.assert_called_once()
        stop.wait.assert_not_called()
        with (
            patch.object(relay, "resolve_peer", side_effect=[peer, None]),
            patch.object(
                relay,
                "_verify_tls",
                side_effect=relay.Boundary("PGADMIN_TLS_LISTENER_NOT_READY"),
            ) as verify,
            self.assertRaisesRegex(relay.Boundary, "PGADMIN_PEER_CHANGED"),
        ):
            relay._await_tls(_PROJECT, peer, object(), stop)
            verify.assert_called_once()

    def test_monotonic_deadline_stops_refused_startup(self):
        peer = self.resolve()
        stop = MagicMock()
        stop.is_set.return_value = False
        code = "PGADMIN_TLS_LISTENER_NOT_READY"
        with (
            patch.object(relay, "resolve_peer", return_value=peer) as ids,
            patch.object(
                relay.time,
                "monotonic",
                side_effect=(0, 1, relay._STARTUP_SECONDS),
            ),
            patch.object(
                relay, "_verify_tls", side_effect=relay.Boundary(code)
            ) as probe,
            self.assertRaisesRegex(relay.Boundary, "^" + code + "$"),
        ):
            relay._await_tls(_PROJECT, peer, object(), stop)
        ids.assert_called_once()
        probe.assert_called_once()
        stop.wait.assert_not_called()

    def test_full_docker_evidence_parsing_shares_startup_deadline(self):
        stop = threading.Event()
        deadline = 123.25

        def inspect_response(fields):
            return "".join(json.dumps(value) + "\n" for value in fields)

        with patch.object(
            relay,
            "docker",
            side_effect=[
                _CID + "\n",
                inspect_response(self.c),
                inspect_response(self.n),
            ],
        ) as docker:
            answer = relay.resolve_peer(_PROJECT, stop, deadline=deadline)
        self.assertEqual(answer, relay.Peer(_CID, _STARTED, _NID, _IP))
        self.assertEqual(
            [c.args[0] for c in docker.call_args_list],
            ["ps", "container", "network"],
        )
        for command in docker.call_args_list:
            self.assertEqual(
                command.kwargs, {"stopped": stop, "deadline": deadline}
            )
        self.assertEqual(docker.call_args_list[1].args[-1], _CID)
        self.assertEqual(docker.call_args_list[2].args[-1], _NID)
