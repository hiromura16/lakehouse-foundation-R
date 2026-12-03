"""ソースに変更を加えず実RESTの直前・直後に照合する証跡を検査。"""

import unittest
from unittest.mock import Mock

from tests.integration.sqlserver.cdc_infrastructure_rest_probe import (
    METHODS,
    observe_call,
)
from tests.test_cdc_infrastructure_secret_gate import (
    SyntheticSecretFound,
    fixture_gate,
)

ARGS = [
    "docker",
    "compose",
    "exec",
    "-T",
    "sample-connect",
    "curl",
    "http://127.0.0.1:8083/connectors",
]
POST = [
    *ARGS,
    "-X",
    "POST",
    "-H",
    "Content-Type: application/json",
    "--data-binary",
    "@-",
]


class CdcRestProbeTest(unittest.TestCase):
    """合成だけで、実呼び出しを変えず一致時に早く止めることを確認。"""

    def probe(self, *, output="{}\n201"):
        """観測専用キャプチャの入力、応答、呼び出しカウンターを生成。"""
        audit = fixture_gate()
        counts = {verb: {"request": 0, "response": 0} for verb in METHODS}
        call = Mock(return_value=(0, output, ""))
        return (
            audit,
            counts,
            call,
            observe_call(call, audit, counts, "sample-connect", "synthetic"),
        )

    def test_actual_post_get_observations(self):
        """POSTとGETの往復を混同せず、実呼び出しは変更しない。"""
        audit, counts, call, checked = self.probe()
        body = '{"name": "synthetic"}'
        verified = checked(POST, {}, data=body)
        call.assert_called_once_with(POST, {}, data=body, raw=False)
        self.assertEqual(verified, (0, "{}\n201", ""))
        checked(ARGS, {})
        self.assertEqual(
            counts,
            {verb: {"request": 1, "response": 1} for verb in METHODS},
        )
        self.assertEqual(audit.observed["rest_request_match"], 4)
        self.assertEqual(audit.observed["rest_response_match"], 2)

    def test_request_match_is_not_sent(self):
        """一致する合成POSTは本体の送信処理前に拒否する。"""
        audit, counts, call, checked = self.probe()
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_PRIVATE_VALUE_FOUND$"
        ):
            checked(POST, {}, data=audit.markers[0].decode())
        call.assert_not_called()
        self.assertIs(audit.matches["rest_request_match"], True)
        self.assertEqual(counts["POST"]["request"], 0)

    def test_response_match_is_not_returned_to_parser(self):
        """成功HTTPだけでなくエラー応答でも本文一致を秘匿して拒否する。"""
        marker = fixture_gate().markers[0].decode()
        audit, counts, call, checked = self.probe(output=marker + "\n409")
        with self.assertRaisesRegex(
            SyntheticSecretFound, "^SYNTHETIC_PRIVATE_VALUE_FOUND$"
        ):
            checked(POST, {}, data="{}")
        call.assert_called_once()
        self.assertIs(audit.matches["rest_response_match"], True)
        self.assertEqual(counts["POST"], {"request": 1, "response": 0})
        self.assertNotIn(marker, audit.receipt())

    def test_wrong_service_or_route_is_not_called(self):
        """所有worker以外や未知の操作を観測済みとして認めない。"""
        for i, value in (
            (4, "wrong-service"),
            (-1, "http://127.0.0.1:8083/connectors/other"),
        ):
            with self.subTest(i=i):
                _, _, call, checked = self.probe()
                args = ARGS.copy()
                args[i] = value
                with self.assertRaises(SyntheticSecretFound):
                    checked(args, {})
                call.assert_not_called()
