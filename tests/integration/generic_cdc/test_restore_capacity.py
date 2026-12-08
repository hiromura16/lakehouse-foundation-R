"""復元用1接続制限は、明示された容量拒否以外を認めない。"""

import unittest
from ipaddress import IPv4Address

from control_backup_probe import is_capacity_refusal

_MESSAGE = (
    "too many connections for database "
    '"foundation_r_cdc_control_restore_check"'
)
_ADDRESS = str(IPv4Address(int.from_bytes(bytes((192, 0, 2, 5)), "big")))
_PREFIX = (
    f'connection failed: connection to server at "{_ADDRESS}", '
    "port 5432 failed: FATAL:  "
)


class ConnectError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.sqlstate = code


class RestoreCapacityTest(unittest.TestCase):
    def test_exact_sqlstate_and_controlled_fatal_shapes(self):
        self.assertTrue(is_capacity_refusal(ConnectError("", "53300")))
        for prefix in (
            _PREFIX,
            f'connection to server at "catalog-db" ({_ADDRESS}), '
            "port 5432 failed: FATAL: ",
        ):
            with self.subTest(prefix=prefix):
                self.assertTrue(
                    is_capacity_refusal(ConnectError(prefix + _MESSAGE + "\n"))
                )

    def test_refuses_auth_network_wrong_db_and_other_fatal_messages(self):
        for msg, code in (
            (_PREFIX + _MESSAGE, "28P01"),
            (_PREFIX + "password authentication failed", None),
            (_PREFIX + 'too many connections for role "fixture"', None),
            (_PREFIX + 'too many connections for database "postgres"', None),
            (_PREFIX + "remaining connection slots are reserved", None),
            (_PREFIX + _MESSAGE + " trailing secret", None),
            (_PREFIX + _MESSAGE + "\nnetwork failure", None),
            (_PREFIX.replace("5432", "5433") + _MESSAGE, None),
            (_PREFIX.replace(_ADDRESS, "other.invalid") + _MESSAGE, None),
            ("connection refused HTTP 503", None),
            ("FATAL:  " + _MESSAGE, None),
        ):
            with self.subTest(msg=msg, code=code):
                self.assertFalse(is_capacity_refusal(ConnectError(msg, code)))
