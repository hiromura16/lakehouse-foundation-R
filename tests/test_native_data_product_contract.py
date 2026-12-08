"""現行Gold契約と廃止済みCDC公開経路を混同しないための検査。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from native import check_contracts


class NativeDataProductContractTest(unittest.TestCase):
    """本物の公開契約を使い、各不一致を閉じて検出する。"""

    def setUp(self):
        """製品契約とOpenAPIを一時ファイルに独立複製する。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog = "contracts/native/data-products.json"
        self.openapi = "native/openapi.json"
        for name in (self.catalog, self.openapi):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((check_contracts.ROOT / name).read_bytes())

    def mutate(self, name, change):
        """テスト専用の契約を一項目だけ更新する。"""
        path = self.root / name
        doc = json.loads(path.read_bytes())
        change(doc)
        path.write_text(json.dumps(doc))

    def validate(self):
        """アプリを起動せず公開契約チェックの入口を呼ぶ。"""
        with patch.object(check_contracts, "ROOT", self.root):
            check_contracts.validate_data_products()

    def test_exact_registry_and_current_routes(self):
        """ファイルとSQLの正本がAPIの経路と一致する。"""
        self.validate()

    def test_retired_channel_is_rejected(self):
        """CDC旧チャネルが台帳に戻っても黙って無視しない。"""
        name = "factory_daily_production"
        self.mutate(
            self.catalog,
            lambda x: x["datasets"][name]["channels"].append("cdc"),
        )
        with self.assertRaisesRegex(SystemExit, "契約が不正"):
            self.validate()

    def test_retired_route_is_rejected(self):
        """製品台帳を消しただけでは旧公開経路を許さない。"""
        self.mutate(
            self.openapi,
            lambda x: x["paths"].update({"/v1/cdc/gold/{dataset}": {}}),
        )
        with self.assertRaisesRegex(SystemExit, "廃止済み"):
            self.validate()

    def test_required_routes_are_not_optional(self):
        """既存のファイル・SQL経路はどちらも引き続き必須とする。"""
        for route in ("/v1/gold/{dataset}", "/v1/sql/gold/{dataset}"):
            with self.subTest(route=route):
                self.mutate(self.openapi, lambda x: x["paths"].pop(route))
                with self.assertRaisesRegex(SystemExit, "必須API経路"):
                    self.validate()
                (self.root / self.openapi).write_bytes(
                    (check_contracts.ROOT / self.openapi).read_bytes()
                )

    def test_existing_dataset_enumeration_remains_exact(self):
        """ファイル・SQLAPIの公開対象の不足や追加を拒否する。"""
        routes = {
            "files": "/v1/gold/{dataset}",
            "sql": "/v1/sql/gold/{dataset}",
        }
        for channel, route in routes.items():
            for missing in (True, False):
                with self.subTest(route=route, missing=missing):

                    def change(doc):
                        params = doc["paths"][route]["get"]["parameters"]
                        values = next(
                            item["schema"]["enum"]
                            for item in params
                            if item.get("name") == "dataset"
                        )
                        if missing:
                            values.pop()
                        else:
                            values.append("unexpected_dataset")

                    self.mutate(self.openapi, change)
                    try:
                        with self.assertRaisesRegex(
                            SystemExit,
                            rf"API仕様が異なります。経路 {channel}$",
                        ):
                            self.validate()
                    finally:
                        (self.root / self.openapi).write_bytes(
                            (check_contracts.ROOT / self.openapi).read_bytes()
                        )
