"""ホスト受入ハーネスで使う上流v1.5.1の契約を単体で確認する。"""

import json
import unittest
from email.message import Message
from unittest.mock import Mock, patch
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

    def test_operator_write_denial_fails_positive_contract(self):
        """管理モードで送信できない状態は正常とみなさない。"""
        client = Mock()
        client.json.return_value = {"name": ui.TOPIC}
        client.request.return_value = (403, {}, b"")
        broker = Mock()
        with self.assertRaisesRegex(ui.AcceptanceError, "UI_PRODUCE_MESSAGE"):
            ui.check_write_read(
                broker, client, ui.BASE + "/topics/" + ui.TOPIC
            )
        broker.kafka.assert_not_called()

    def test_read_only_denies_exact_write_routes(self):
        """固定APIの八操作が403以外なら合成受入を失敗させる。"""
        client = Mock()
        client.request.return_value = (403, {}, b"")
        topic = ui.BASE + "/topics/" + ui.TOPIC
        group = ui.BASE + "/consumer-groups/" + ui.GROUP
        ui.require_read_only_mutations_denied(client, topic)
        self.assertEqual(
            [
                (call.kwargs["method"], call.args[0])
                for call in client.request.call_args_list
            ],
            [
                ("POST", ui.BASE + "/topics"),
                ("POST", topic + "/messages"),
                ("DELETE", topic),
                ("DELETE", topic + "/messages"),
                ("PATCH", topic),
                ("DELETE", group),
                ("DELETE", group + "/topics/" + ui.TOPIC),
                ("POST", group + "/offsets"),
            ],
        )
        client.request.return_value = (200, {}, b"")
        with self.assertRaisesRegex(
            ui.AcceptanceError, "READ_ONLY_TOPIC_CREATE_HTTP_200"
        ):
            ui.require_read_only_mutations_denied(client, topic)


class HostedScanGateTest(unittest.TestCase):
    """通常起動と違い、隔離受入では取得済み証跡を先に確認する。"""

    def test_hosted_run_without_scan_receipts_does_not_start(self):
        """ワークフロー以外から直接呼んでも証跡なしでは起動しない。"""
        with (
            patch("sys.argv", ["acceptance", "run", "/missing"]),
            patch.object(ui, "Fixture") as fixture,
            patch.object(ui, "check_scan", side_effect=FileNotFoundError),
            patch.object(ui, "acceptance") as start,
            self.assertRaises(SystemExit) as error,
        ):
            ui.main()
        self.assertEqual(error.exception.code, 1)
        fixture.assert_called_once()
        start.assert_not_called()


class HealthFixtureTest(unittest.TestCase):
    """合成ランナーの実行前検査が緩くならないようにする。"""

    def test_both_services_require_direct_wget_and_proxy(self):
        """単一文字列、角括弧付きURL、localhost除外をすべて拒否する。"""
        for service in ("cdc-ui", ui.INGRESS_SERVICE):
            for invalid in (
                "CMD wget -Y off -q -O /dev/null /actuator/health",
                [*ui.HEALTH_TEST[:-1], f"[{ui.HEALTH_TEST[-1]}]"],
                None,
            ):
                with self.subTest(service=service, invalid=invalid):
                    model = {
                        "services": {
                            key: {
                                "healthcheck": {"test": ui.HEALTH_TEST.copy()},
                                "environment": ui.PROXY_FIXTURE_ENV.copy(),
                            }
                            for key in ("cdc-ui", ui.INGRESS_SERVICE)
                        }
                    }
                    ui.verify_fixture_health(model)
                    definition = model["services"][service]
                    if invalid:
                        definition["healthcheck"]["test"] = invalid
                        label = "HEALTHCHECK_COMPOSE_ARGV"
                    else:
                        definition["environment"]["no_proxy"] = "127.0.0.1"
                        label = "HEALTHCHECK_COMPOSE_PROXY"
                    with self.assertRaisesRegex(ui.AcceptanceError, label):
                        ui.verify_fixture_health(model)


class BrokerRecordTest(unittest.TestCase):
    """合成brokerの全文照合と値を公開しない診断を固定する。"""

    def test_exact_records_in_order(self):
        """Partition 0の期待位置と値を全件照合する。"""
        ui.require_broker_records(
            b"Partition:0\tOffset:0\tfirst\nPartition:0\tOffset:1\tsecond\n",
            (b"first", b"second"),
            "RECORD_TEST",
        )

    def test_bad_stdout_is_not_ignored(self):
        """旧CLI警告・欠損・余分なレコード・位置・値の相違は失敗する。"""
        first = b"Partition:0\tOffset:0\tfirst\n"
        cases = (
            (b"", "count-mismatch lines=0"),
            (b"deprecated option\n" + first, "count-mismatch lines=2"),
            (first + first, "count-mismatch lines=2"),
            (b"raw-private-detail\n", "unexpected-format"),
            (b"Partition:0\tOffset:1\tfirst\n", "unexpected-position"),
            (b"Partition:1\tOffset:0\tfirst\n", "unexpected-position"),
            (b"Partition:0\tOffset:0\tprivate-detail\n", "unexpected-value"),
        )
        for stdout, reason in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(ui.AcceptanceError) as ctx:
                    ui.require_broker_records(
                        stdout, (b"first",), "RECORD_TEST"
                    )
                self.assertEqual(
                    str(ctx.exception), f"RECORD_TEST stdout={reason}"
                )


class ImageIdentityTest(unittest.TestCase):
    """実行イメージ照合をDockerの両ストア形式で固定する。"""

    def setUp(self):
        """公式固定のmanifest/configを使う合成inspectを初期化する。"""
        self.descriptor = {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "digest": ui.UI_MANIFEST,
            "platform": {"os": "linux", "architecture": "amd64"},
        }
        self.inspect = {
            "Id": ui.UI_MANIFEST,
            "Descriptor": self.descriptor,
            "Os": "linux",
            "Architecture": "amd64",
            "RepoDigests": [ui.UI_REF],
        }
        self.running = {
            "Config": {"Image": ui.cdc_ui_scan.IMAGE},
            "Image": ui.UI_MANIFEST,
            "ImageManifestDescriptor": self.descriptor,
        }

    def test_containerd_manifest_store(self):
        """manifest IDに加えて、実行時descriptorも必須にする。"""
        receipt = ui.verify_pulled_identity(self.inspect)
        self.assertEqual(receipt, (ui.UI_MANIFEST, True))
        ui.verify_running_identity(self.running, receipt, ui.cdc_ui_scan.IMAGE)
        self.running["Image"] = ui.cdc_ui_scan.CONFIG
        ui.verify_running_identity(self.running, receipt, ui.cdc_ui_scan.IMAGE)
        self.running.pop("ImageManifestDescriptor")
        with self.assertRaises(ui.AcceptanceError):
            ui.verify_running_identity(
                self.running, receipt, ui.cdc_ui_scan.IMAGE
            )

    def test_classic_config_store(self):
        """従来ストアはRepoDigestと正確なconfig IDを組み合わせる。"""
        self.inspect["Id"] = ui.cdc_ui_scan.CONFIG
        self.inspect.pop("Descriptor")
        self.running["Image"] = ui.cdc_ui_scan.CONFIG
        self.running.pop("ImageManifestDescriptor")
        receipt = ui.verify_pulled_identity(self.inspect)
        self.assertEqual(receipt, (ui.cdc_ui_scan.CONFIG, False))
        ui.verify_running_identity(self.running, receipt, ui.cdc_ui_scan.IMAGE)

    def test_wrong_target_ids_and_repository_rejected(self):
        """同名別digestや別レポジトリを許容しない。"""
        wrong_id = "sha256:" + "1" * 64
        for key, value in (
            ("Id", wrong_id),
            ("Descriptor", {**self.descriptor, "digest": wrong_id}),
            ("Descriptor", None),
            ("RepoDigests", ["ghcr.io/other/name@" + ui.UI_MANIFEST]),
            ("Architecture", "arm64"),
        ):
            with self.subTest(key=key), self.assertRaises(ui.AcceptanceError):
                ui.verify_pulled_identity({**self.inspect, key: value})
        receipt = ui.verify_pulled_identity(self.inspect)
        for key, value in (
            ("Image", wrong_id),
            (
                "ImageManifestDescriptor",
                {**self.descriptor, "digest": ui.cdc_ui_scan.CONFIG},
            ),
            ("Config", {"Image": "ghcr.io/other/name@" + ui.UI_MANIFEST}),
        ):
            with self.subTest(key=key), self.assertRaises(ui.AcceptanceError):
                ui.verify_running_identity(
                    {**self.running, key: value}, receipt, ui.cdc_ui_scan.IMAGE
                )

    def test_diagnostics_only_show_known_public_values(self):
        """不明入力値やinspect全体を例外に残さない。"""
        with self.assertRaisesRegex(
            ui.AcceptanceError, "id=other os=other arch=other"
        ) as caught:
            ui.verify_pulled_identity(
                {
                    "Id": "fixture-private-string",
                    "Os": "unknown",
                    "Architecture": "unknown",
                    "Config": {"secret": "fixture-private-string"},
                }
            )
        self.assertNotIn("fixture-private-string", str(caught.exception))


class PortScopeTest(unittest.TestCase):
    """宣言されたmappingと実在するmappingを区別する。"""

    def setUp(self):
        """Docker inspectとportの形式の合成値を用意する。"""
        self.bind = {
            "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18513"}]
        }
        self.inspect = {
            "HostConfig": {"PortBindings": self.bind},
            "NetworkSettings": {"Ports": {**self.bind, "80/tcp": None}},
        }
        self.live = b"8080/tcp -> 127.0.0.1:18513\n"

    def test_loopback_verified(self):
        """明示ループバックにのみ実マッピングがある。"""
        ui.verify_port_publication(self.inspect, self.live)

    def test_internal_only_recorded_not_published(self):
        """内部bridgeで宣言だけが残る状態は拒否する。"""
        self.inspect["NetworkSettings"]["Ports"] = {"8080/tcp": None}
        with self.assertRaisesRegex(
            ui.AcceptanceError, "config=loopback runtime=absent live=absent"
        ):
            ui.verify_port_publication(self.inspect, b"")

    def test_unpublished_needs_all_three(self):
        """UI本体とbrokerは宣言も実マッピングも持たない。"""
        empty = {
            "HostConfig": {"PortBindings": {}},
            "NetworkSettings": {"Ports": {"8080/tcp": None}},
        }
        ui.verify_port_publication(empty, b"", unpublished="NO_DIRECT_PORT")
        with self.assertRaisesRegex(ui.AcceptanceError, "NO_DIRECT_PORT"):
            ui.verify_port_publication(
                empty, self.live, unpublished="NO_DIRECT_PORT"
            )

    def test_broad_live_mapping_fails(self):
        """0.0.0.0や追加ポートが実際に公開されると拒否する。"""
        broad = b"8080/tcp -> 0.0.0.0:18513\n"
        with self.assertRaises(ui.AcceptanceError):
            ui.verify_port_publication(self.inspect, broad)
