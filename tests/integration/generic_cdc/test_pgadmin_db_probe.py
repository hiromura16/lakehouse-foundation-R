"""PostgreSQL readerの合格・失敗条件を実接続せず検査する。"""

import importlib.util
import io
import sys
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class FakePgError(Exception):
    """PostgreSQLが返したSQLSTATEだけを合成する。"""

    def __init__(self, code):
        super().__init__("synthetic diagnostic that must not go to CI")
        self.sqlstate = code


def module():
    """Hosted初期単体検査にはpsycopgのインストールを要求しない。"""
    path = Path(__file__).with_name("pgadmin_db_probe.py")
    spec = importlib.util.spec_from_file_location("db_probe_under_test", path)
    target = importlib.util.module_from_spec(spec)
    fake = SimpleNamespace(Error=FakePgError, OperationalError=FakePgError)
    with patch.dict(sys.modules, {"psycopg": fake}):
        spec.loader.exec_module(target)
    return target


class FakeConnection:
    """SQLと必須rollback指定を記録し、指定の結果を返す。"""

    def __init__(self, sqlstate):
        self.code = sqlstate
        self.calls = []
        self.rollback = []

    @contextmanager
    def transaction(self, *, force_rollback):
        try:
            yield
        finally:
            self.rollback.append(force_rollback)

    def execute(self, statement):
        self.calls.append(statement.split()[0])
        if self.code:
            raise FakePgError(self.code)


class ReaderDbProbeTest(unittest.TestCase):
    """全否定操作が正しい状態で返り、それ以外は停止する。"""

    def test_exact_insufficient_privilege_for_all_mutations(self):
        conn = FakeConnection("42501")
        out = io.StringIO()
        with redirect_stdout(out):
            module().verify_reader_denials(conn)
        self.assertEqual(conn.calls, ["INSERT", "UPDATE", "DELETE", "CREATE"])
        self.assertEqual(conn.rollback, [True] * 4)
        self.assertEqual(
            out.getvalue().splitlines(),
            [
                "GENERIC_CDC_PGADMIN_POSTGRES_DENIED=" + name
                for name in ("INSERT", "UPDATE", "DELETE", "DDL")
            ],
        )

    def test_unexpected_success_or_unrelated_sql_error_is_not_denial(self):
        for code, reason in (
            (None, "FIXTURE_READER_MUTATION_ACCEPTED_INSERT"),
            ("42P01", "FIXTURE_READER_DENIAL_UNPROVEN"),
        ):
            with self.subTest(code=code):
                conn = FakeConnection(code)
                out = io.StringIO()
                with (
                    redirect_stdout(out),
                    self.assertRaisesRegex(ValueError, "^" + reason + "$"),
                ):
                    module().verify_reader_denials(conn)
                self.assertEqual(conn.rollback, [True])
                self.assertEqual(out.getvalue(), "")
