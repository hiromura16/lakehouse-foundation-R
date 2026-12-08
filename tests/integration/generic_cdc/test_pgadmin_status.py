"""pgAdminの診断は起動ログや外部接続先を出力しない。"""

import unittest

from pgadmin_status import binding_result, classify_startup, ready_binding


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

    def test_only_product_ready_line_can_supply_browser_endpoint(self):
        correct = "CDC_PGADMIN_LOOPBACK_READY=127.0.0.1:18443\n"
        self.assertEqual(ready_binding(correct), "127.0.0.1:18443")
        for text in (
            "127.0.0.1:18443\n",
            correct + correct,
            correct.replace("127.0.0.1", "0.0.0.0"),
            correct.replace("18443", "0"),
            correct.replace("\n", "\r\n"),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                ready_binding(text)
