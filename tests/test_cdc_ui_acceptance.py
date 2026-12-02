"""ホスト受入ハーネスで使う上流v1.5.1の契約を単体で確認する。"""

import json
import unittest
from email.message import Message
from urllib.parse import parse_qs, urlsplit

from tests.integration.cdc_ui import acceptance as ui


class ContractTest(unittest.TestCase):
    """ダミー応答でリクエストの方式を固定する。実機受入は別ジョブ。"""

    def test_topic_and_message_wire_contract(self):
        """作成200、Stringで送信し、v2のEARLIESTで正確に再読取する。"""
        section = ui.BASE + "/topics/" + ui.TOPIC
        msg = Message()
        msg["content-type"] = "text/event-stream"
        event = json.dumps(
            {
                "type": "MESSAGE",
                "message": {
                    "timestamp": "2026-12-03T00:00:00Z",
                    "partition": 0,
                    "offset": 0,
                    "key": ui.KEY,
                    "value": ui.VALUE,
                    "headers": ui.HEADERS,
                },
            }
        )
        self_outer = self

        class Dummy:
            """上流v1.5.1の正常系に限定したテストダブル。"""

            def json(self, route, *, payload=None, expected=200):
                """話題作成が200で、取得経路は名前を検査する。"""
                self_outer.assertEqual(expected, 200)
                if route == ui.BASE + "/topics":
                    self_outer.assertEqual(payload["name"], ui.TOPIC)
                elif route == section + "/config":
                    return [{"name": "retention.ms"}]
                else:
                    self_outer.assertEqual(route, section)
                return {
                    "name": ui.TOPIC,
                    "partitions": [
                        {"partition": 0, "offsetMin": 0, "offsetMax": 1}
                    ],
                }

            def request(self, route, *, payload=None):
                """POSTとGETを区別し、旧メッセージ取得経路を拒否する。"""
                if payload is not None:
                    self_outer.assertEqual(route, section + "/messages")
                    self_outer.assertEqual(payload["keySerde"], "String")
                    self_outer.assertEqual(payload["valueSerde"], "String")
                    return 200, {}, b""
                uri = urlsplit(route)
                self_outer.assertEqual(uri.path, section + "/messages/v2")
                self_outer.assertEqual(
                    parse_qs(uri.query),
                    {
                        "mode": ["EARLIEST"],
                        "partitions": ["0"],
                        "limit": ["1"],
                        "keySerde": ["String"],
                        "valueSerde": ["String"],
                    },
                )
                return 200, msg, ("data:" + event + "\n\n").encode()

        class Broker:
            """タイムスタンプ比較用の合成レコードを1件だけ返す。"""

            def kafka(self, *_args):
                """日付は2026年12月3日00:00:00 UTC（ミリ秒）。"""
                return f"CreateTime:1796256000000\t{ui.VALUE}\n".encode()

        ui.check_write_read(Broker(), Dummy(), section)
