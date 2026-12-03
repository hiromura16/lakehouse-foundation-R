"""公式 DuckDB UI の専用入口が意図せず非ループバックを開かない。"""

import ipaddress
import os
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / (
    "infra/duckdb-ui/start-ingress.sh"
)


# 仮想アドレスはテスト用サブネットから生成し、接続には使わない。
LAB_NETWORK = ipaddress.ip_network("192.168.20.0/24")
LAB_HOST = str(LAB_NETWORK[42])
OTHER_LAB_HOST = str(LAB_NETWORK[41])


class DuckDBIngressTest(unittest.TestCase):
    """Compose が使う起動スクリプト自身の判断を、通信なしで検査する。"""

    def check(self, **overrides):
        """外部環境を引き継がず、今回の入力だけを評価する。"""
        environment = {"PATH": os.defpath, **overrides}
        return subprocess.run(
            ["/bin/sh", str(SCRIPT), "--check"],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_loopback_default_does_not_require_attestation(self):
        outcome = self.check()
        self.assertEqual(outcome.returncode, 0)
        self.assertEqual(
            outcome.stdout, "bind=127.0.0.1\nauthority=127.0.0.1:18514\n"
        )
        explicit = self.check(
            DUCKDB_UI_BIND_IP="127.0.0.1",
            DUCKDB_UI_BROWSER_HOST="127.0.0.1",
        )
        self.assertEqual(explicit.stdout, outcome.stdout)
        self.assertEqual(explicit.returncode, 0)

    def test_non_loopback_requires_both_explicit_attestations(self):
        for bind in (LAB_HOST, "0.0.0.0"):
            for consent, attestation in (
                ("", "yes"),
                ("yes", ""),
                ("true", "yes"),
                ("yes", "true"),
            ):
                with self.subTest(bind=bind, consent=consent, net=attestation):
                    self.assertEqual(
                        self.check(
                            DUCKDB_UI_BIND_IP=bind,
                            DUCKDB_UI_BROWSER_HOST=LAB_HOST,
                            DUCKDB_UI_ACCEPT_UNAUTHENTICATED_LAN=consent,
                            DUCKDB_UI_LAN_ISOLATION_ATTESTED=attestation,
                        ).returncode,
                        2,
                    )

    def test_private_interface_and_opted_in_wildcard_are_accepted(self):
        for bind in (LAB_HOST, "0.0.0.0"):
            with self.subTest(bind=bind):
                outcome = self.check(
                    DUCKDB_UI_BIND_IP=bind,
                    DUCKDB_UI_BROWSER_HOST=LAB_HOST,
                    DUCKDB_UI_ACCEPT_UNAUTHENTICATED_LAN="yes",
                    DUCKDB_UI_LAN_ISOLATION_ATTESTED="yes",
                )
                self.assertEqual(outcome.returncode, 0)
                self.assertIn(f"bind={bind}\n", outcome.stdout)
                self.assertIn(f"authority={LAB_HOST}:18514\n", outcome.stdout)

    def test_dns_or_mismatched_authority_cannot_be_attested(self):
        for bind, host in (
            ("0.0.0.0", "127.0.0.1"),
            ("0.0.0.0", "hostname.invalid"),
            (OTHER_LAB_HOST, LAB_HOST),
        ):
            with self.subTest(bind=bind, host=host):
                self.assertEqual(
                    self.check(
                        DUCKDB_UI_BIND_IP=bind,
                        DUCKDB_UI_BROWSER_HOST=host,
                        DUCKDB_UI_ACCEPT_UNAUTHENTICATED_LAN="yes",
                        DUCKDB_UI_LAN_ISOLATION_ATTESTED="yes",
                    ).returncode,
                    2,
                )
