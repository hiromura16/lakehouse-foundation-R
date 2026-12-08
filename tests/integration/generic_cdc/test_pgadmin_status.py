"""pgAdminの診断は起動ログや外部接続先を出力しない。"""

import unittest

from pgadmin_status import binding_result, classify_startup


class PgAdminStatusTest(unittest.TestCase):
    def test_reports_fixed_codes_without_including_startup_log(self):
        self.assertEqual(
            classify_startup(
                "secret does not appear to be a valid email address"
            ),
            "LOGIN_EMAIL_REJECTED",
        )
        self.assertEqual(
            classify_startup("native service addresses and secrets"),
            "UNDETERMINED",
        )

    def test_rejects_public_ambiguous_empty_and_zero_port(self):
        self.assertEqual(
            binding_result("127.0.0.1:18443\n"), "LOOPBACK_VERIFIED"
        )
        for value, expected in (
            ("0.0.0.0:18443", "NON_LOOPBACK_OR_INVALID"),
            ("[::]:18443", "NON_LOOPBACK_OR_INVALID"),
            ("127.0.0.1:0", "PORT_OUT_OF_RANGE"),
            ("127.0.0.1:65536", "PORT_OUT_OF_RANGE"),
            ("127.0.0.1:18443\n[::1]:18443\n", "AMBIGUOUS"),
            ("\n", "MISSING"),
        ):
            with self.subTest(value=value):
                self.assertEqual(binding_result(value), expected)
