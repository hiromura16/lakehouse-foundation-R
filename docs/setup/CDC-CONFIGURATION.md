# CDC対象テーブルの設定と初期化

<!-- doc-purpose:start -->
> **役割:** CDC対象表、名前空間、環境別設定の保存先を決める。
>
> **対象読者:** 基盤構築担当 / 運用担当
>
> **読むタイミング:** 専用CDCのPoCを準備し、設定や稼働資源を照合するとき。
>
> **前提となる資料:** [Foundation R CDC Infrastructure](<../reviews/cdc-infrastructure.md>)
>
> **次に読む資料:** [GitHub Actionsの検査一覧と使い方](<../testing/CI.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

SQL Serverでどの表をCDCの対象にするかは、バージョン付きの
JSONで指定します。例は `infra/cdc-infrastructure/config/examples/generic-cdc-tables-minimal.json`
と `infra/cdc-infrastructure/config/examples/generic-cdc-tables-multiple.json`、形式は
`infra/cdc-infrastructure/config/schema/generic-cdc-tables-v1.schema.json` にあります。
このファイルは対象表の一覧であり、データ投入アプリの設定や、
下流の整形・配置先を指定する既存のマッピングではありません。

## コードと変更可能な設定の境界

対象設定は `generic-cdc-tables.json`（`schema_version: 1`）だけです。
接続元DBは `source.database` に指定し、1設定につき1DBを選びます。
業務名を固定せず、DBAがCDCを有効にしたスキーマ・表を列挙します。
主キーは順序付きの `primary_key`、最新状態の生成可否は `current_state`。
主キーがなければ空配列かつ `current_state: false` です。
有効表がゼロ、設定キーが余る、同名が重複する場合は停止します。
設定だけで、固定された業務列やDDLを補いません。
`capture_generation` はDBAが確認したCapture世代の合意済み識別子です。
形式は `capture-` に小文字のSHA-256（64桁）を続けた値で、設定例の値は
合成用であり実DBにコピーしません。Connectorは該当するKafkaトピック
だけに `x-foundation-cdc-generation` を付けます。無印・不一致・重複は
隔離し、確定位置を進めません。ヘッダー一致は、DBAが確認した世代との
設定整合を示すもので、SQL Serverの実世代を自動調査した証拠ではありません。

[複数表の設定例](../../infra/cdc-infrastructure/config/examples/generic-cdc-tables-multiple.json)
と [汎用CDCのJSON Schema](../../infra/cdc-infrastructure/config/schema/generic-cdc-tables-v1.schema.json)
を参照してください。固定の表一覧や旧形式との互換処理・設定移行はありません。
新しい環境ではこの契約で設定を作成します。
同じDBA確認値を使用する場合は、既存の `capture-receipt.json` と
`capture_generation` を再利用できます。

### SQL Server名とKafka名

Unicode文字や名前中の空白を含む対応可能なSQL Server名は、置換もUnicode
正規化もせず、Connectorの正規表現でリテラルとして照合します。Kafka名に
使えない文字だけは、Debezium 3.7.1の命名に従いUTF-16単位で `_` に
変換します。SQL Serverの実ソース名と主キー列名は変更しません。
変換後の衝突（Kafkaのメトリクス名も含む）や249文字を超える名前は停止します。
区切りとの区別が証明できないドット・カンマ、曖昧な先頭／末尾の空白も拒否します。
これらの識別子は、Debezium側の構造化された選択・命名が確認できるまで対象外です。

## 非公開設定と隔離

`scripts/cdc_infrastructure.py --table-config <絶対パス> validate-config`
は公開設定の構文と期待するトピックを照合するだけです。Connector登録は
別の新しい名前空間を明示し、SQL Serverを操作するDBAと調整してください。
現在使っているトピック、Connector、制御DBを自動的に切り替えません。

Consumerは `deploy/sources/compose.cdc.yaml` を重ねた
`native-cdc`（`python -m native.cdc`）です。マウント入力は次のとおりです。

| 入力 | 用途 |
| --- | --- |
| `CDC_TABLE_CONFIG_FILE` | 汎用CDCの対象表を指定する `schema_version: 1` のJSON。 |
| `CDC_SETTINGS_FILE` | Kafka接続等の非公開設定。ConsumerのUIDで所有し、mode 0600に限定。 |
| `CDC_CONTROL_PASSWORD_FILE` | CDCアプリロールだけの秘密。 |
| `CDC_HBA_FILE` | 既存のPostgreSQL接続条件を保存し、CDCロールを専用DBだけへ隔離したHBA。 |
| `CDC_BROKER_CA_FILE` | 独自CAが必要なTLS接続の検証材料。 |

`topic_prefix` は新しい `foundation-r-cdc-...`、`group_id` は同じ接頭辞に
`-generic-consumer` を付けます。設定値にKafka管理・コミット設定を
混ぜず、秘密をGit・ログに置きません。KafkaはTLSが通常です。
既存 `catalog-db` の専用DBを使用し、DBポートをホストへ公開しません。
