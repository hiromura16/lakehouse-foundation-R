"""内部TLS探針はTCP拒否以外を再試行せず、TLSピンを確認する。"""

import ssl
import unittest
from unittest.mock import MagicMock, patch

from pgadmin_tls_probe import ProbeFailed, prove


class PgAdminTlsProbeTest(unittest.TestCase):
    def test_only_tcp_refusal_is_retried_and_pinned(self):
        context = MagicMock()
        tls = context.wrap_socket.return_value.__enter__.return_value
        tls.getpeercert.return_value = b"pinned"
        with (
            patch("pgadmin_tls_probe.time.monotonic", return_value=10),
            patch("pgadmin_tls_probe.time.sleep") as sleep,
            patch(
                "pgadmin_tls_probe.socket.create_connection",
                side_effect=[ConnectionRefusedError(), MagicMock()],
            ) as tcp,
        ):
            prove("private-test-peer", context, b"pinned", deadline=20)
        self.assertEqual(tcp.call_count, 2)
        for attempt in tcp.call_args_list:
            self.assertEqual(attempt.kwargs["timeout"], 3)
        sleep.assert_called_once()
        self.assertEqual(
            context.wrap_socket.call_args.kwargs["server_hostname"],
            "127.0.0.1",
        )

    def test_other_network_and_tls_errors_are_terminal(self):
        for error, code in (
            (TimeoutError("private-path"), "INTERNAL_TCP_FAILED"),
            (ConnectionRefusedError(), "TCP_LISTENER_NOT_READY"),
        ):
            with (
                self.subTest(code=code),
                patch(
                    "pgadmin_tls_probe.time.monotonic", side_effect=[10, 11]
                ),
                patch(
                    "pgadmin_tls_probe.socket.create_connection",
                    side_effect=error,
                ) as tcp,
                self.assertRaisesRegex(ProbeFailed, "^" + code + "$"),
            ):
                prove("private-test-peer", MagicMock(), b"pinned", deadline=11)
            self.assertEqual(tcp.call_count, 1)
        context = MagicMock()
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError()
        with (
            patch("pgadmin_tls_probe.time.monotonic", return_value=10),
            patch("pgadmin_tls_probe.socket.create_connection") as tcp,
            self.assertRaisesRegex(ProbeFailed, "^CERT_IDENTITY_UNVERIFIED$"),
        ):
            prove("private-test-peer", context, b"pinned", deadline=20)
        self.assertEqual(tcp.call_count, 1)

    def test_other_leaf_is_rejected_even_after_tls_handshake(self):
        context = MagicMock()
        tls = context.wrap_socket.return_value.__enter__.return_value
        tls.getpeercert.return_value = b"wrong"
        with (
            patch("pgadmin_tls_probe.time.monotonic", return_value=10),
            patch("pgadmin_tls_probe.socket.create_connection"),
            self.assertRaisesRegex(ProbeFailed, "^CERT_IDENTITY_UNVERIFIED$"),
        ):
            prove("private-test-peer", context, b"pinned", deadline=20)

    def test_handshake_classification_never_retries_or_leaks_original(self):
        for error, code in (
            (TimeoutError("private-path"), "TLS_HANDSHAKE_TIMEOUT"),
            (ssl.SSLEOFError("private-path"), "TLS_HANDSHAKE_PEER_CLOSED"),
            (ConnectionResetError("private-path"), "TLS_HANDSHAKE_TCP_RESET"),
            (ssl.SSLError("private-path"), "TLS_HANDSHAKE_PROTOCOL"),
            (OSError("private-path"), "TLS_HANDSHAKE_UNVERIFIED"),
        ):
            context = MagicMock()
            context.wrap_socket.side_effect = error
            with (
                self.subTest(code=code),
                patch("pgadmin_tls_probe.time.monotonic", return_value=1),
                patch("pgadmin_tls_probe.time.sleep"),
                patch(
                    "pgadmin_tls_probe.socket.create_connection",
                    side_effect=[ConnectionRefusedError(), MagicMock()],
                ) as tcp,
                self.assertRaisesRegex(
                    ProbeFailed, "^" + code + "$"
                ) as detail,
            ):
                prove("private-test-peer", context, b"pinned", deadline=5)
            self.assertEqual(tcp.call_count, 2)
            self.assertEqual(detail.exception.refused, 1)
            context.wrap_socket.assert_called_once()

    def test_sleep_at_deadline_does_not_attempt_another_connection(self):
        with (
            patch("pgadmin_tls_probe.time.monotonic", side_effect=[4, 4.5, 5]),
            patch("pgadmin_tls_probe.time.sleep") as sleep,
            patch(
                "pgadmin_tls_probe.socket.create_connection",
                side_effect=ConnectionRefusedError(),
            ) as tcp,
            self.assertRaisesRegex(
                ProbeFailed, "^TCP_LISTENER_NOT_READY$"
            ) as detail,
        ):
            prove("private-test-peer", MagicMock(), b"pinned", deadline=5)
        self.assertEqual(detail.exception.refused, 1)
        self.assertEqual(tcp.call_args.kwargs["timeout"], 1)
        self.assertEqual(tcp.call_count, 1)
        sleep.assert_called_once_with(0.5)

    def test_late_tcp_success_allows_one_fixed_fifteen_second_handshake(self):
        sock = MagicMock()
        context = MagicMock()
        tls = context.wrap_socket.return_value.__enter__.return_value
        tls.getpeercert.return_value = b"pinned"
        with (
            patch("pgadmin_tls_probe.time.monotonic", return_value=59.75),
            patch(
                "pgadmin_tls_probe.socket.create_connection", return_value=sock
            ) as tcp,
        ):
            prove("private-test-peer", context, b"pinned", deadline=60)
        self.assertEqual(tcp.call_args.kwargs["timeout"], 0.25)
        sock.settimeout.assert_called_once_with(15)
        context.wrap_socket.assert_called_once_with(
            sock, server_hostname="127.0.0.1"
        )
