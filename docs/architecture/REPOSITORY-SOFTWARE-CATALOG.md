# リポジトリのソフトウェア・スクリプト資産台帳

<!-- doc-purpose:start -->
> **役割:** 責務・由来・配備境界・未確認箇所を静的証跡からたどる。
>
> **対象読者:** 開発・設計担当 / 基盤構築担当 / 運用担当
>
> **読むタイミング:** 構成変更、依存更新、初回の資産確認を行うとき。
>
> **前提となる資料:** [アーキテクチャと業務契約](<ARCHITECTURE.md>)
>
> **次に読む資料:** [運用、バックアップ、受入試験](<../operations/OPERATIONS.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

> **静的収集に基づく初回人手レビュー用ドラフト**
> 自動分類は確定判断ではありません。 `review_status=needs-review` を含み、人手確認待ちは776件です。
> 実行時の呼出関係と配備境界はどちらも未確認です。
> 高権限候補4件と破壊的操作候補1件は人手レビュー対象です。
> 自動呼出候補なし225件は孤立と判定していません。
> 厳格な台帳CIは未有効。人手レビューと厳格CIは後続変更で実施します。

対象ソースコミット: `3fd056a9faeafeb82e6f22e39d07c811a0ec11d7`

収集条件: クリーンな追跡済みソースのみ（dirty=false）。

[機械可読正本](../reports/repository-software-catalog.json) / [静的収集証跡](../reports/repository-inventory-evidence.json) / [JSON Schema](../reports/repository-software-catalog.schema.json)

この台帳は実行や配備を伴わない初回レビューのたたき台です。ロックや構成の存在は、採用・稼働・許認可の確認ではありません。ソースコミットは収集対象を識別し、表示用レンダラーと成果物の版はPRの最終コミットで識別します。

## 使い方と判断の境界

1. 標準、CDC、任意運用、比較・隔離PoC、CIを分けます。 外部製品のライセンスと、それを呼び出す自作コードの責務は別です。
2. 呼出関係はJSON内で `auto_*` と `reviewed_*` を分けています。 自動検出なしは未呼出の証拠ではなく、停止・削除の根拠にしません。
3. 高リスク、破壊的操作、機微ファイル、読取制限の順に確認します。 判明していない作用・権限・担当・ライセンスは未確認です。
4. 例外・誤検出・未対応構造を人手で確定後にだけ厳格CIを検討します。 既存のリポジトリCIは使いますが、厳格な台帳CIは追加しません。

収集では、システムに導入したPyYAML、または通常の仮想環境内のPyYAMLを使います。検証可能な範囲にパーサーがなければ未解析として扱い、構成を推測しません。

再生成時は、収集スクリプトを含む対象コミットのクリーンな別checkoutで証跡を一時ファイルに書きます。成果物用のcheckoutで `tools/docs/repository_catalog.py` に `--evidence`、`--catalog`、`--markdown` を渡して生成します。`--check` を追加すると、書き換えずに対象版・範囲・参照・表示の一致を検査します。

## 静的集計

| 項目 | 件数 |
| --- | ---: |
| 追跡ファイル | 600 |
| POSIX実行bit | 5 |
| Pythonファイル | 283 |
| Shellファイル | 14 |
| SQLファイル | 28 |
| ブラウザーJavaScript | 5 |
| Python起点候補 | 158 |
| Composeファイル候補 | 36 |
| 解析できたComposeサービス | 103 |
| 解析できたワークフロージョブ | 30 |
| 異なるサービス名 | 62 |
| 異なる上流イメージ参照 | 25 |
| 変数指定のイメージを持つ定義 | 21 |
| 台帳レコード | 776 |
| 高変更リスク候補 | 241 |
| 強い権限の確認候補（明示分） | 4 |
| 破壊性を記載した資産（明示分） | 1 |
| 初回人手確認待ち | 776 |

検出したサービスは解析できた定義単位の件数です。合成オーバーレイと標準サービスを合算した数は稼働コンテナ数ではありません。

追跡ファイル600件はGitで追跡された物理ファイルの件数です。台帳776件は物理ファイルに加え、外部製品、Composeサービス、自作アプリケーション、比較評価コンポーネント、生成物などを扱う資産レコードの件数です。資産の種類によってはファイル自体の分類にも使うため、追跡ファイル数と用途別件数を足した値ではありません。
件数の内訳は以下のとおりです。

| IDの区分 | 件数 |
| --- | ---: |
| `bundle` | 1 |
| `compose-service` | 103 |
| `file` | 600 |
| `product` | 42 |
| `workflow-job` | 30 |

比較評価66件と隔離PoC400件は区分に重複があり、単純合計できません。

## 静的収集時の伏字・非掲載（redaction）

計735件は静的収集時に値・URL・パス等を伏せた、または証跡に採らなかった回数です。除外したファイルや台帳対象外資産の件数ではありません。同じ対象で複数の理由を数えることがあります。省いた元の値は掲載しません。

| 理由コード | 件数 |
| --- | ---: |
| `config-value-omitted` | 23 |
| `image-value-omitted` | 3 |
| `invalid-url` | 1 |
| `non-allowlisted-host` | 525 |
| `non-public-or-credential-url` | 4 |
| `self-repository-url` | 100 |
| `sensitive-path-omitted` | 4 |
| `sensitive-url-path` | 24 |
| `url-fragment` | 42 |
| `url-query` | 9 |

## 後続レビュー計画

1. 高権限・破壊的操作の候補を先に確認し、作用と権限を記録する。
2. 台帳の未確認レコードを確認し、実行時の呼出と配備境界の証跡を後続変更で記録する。候補なしは孤立ではなく未判定とする。
3. 誤検出・例外・未対応の構造を人手で整理してから、厳格な台帳CIを別の変更で有効化する。

## 用途から探す

| 区分（重複あり） | 件数 |
| --- | ---: |
| acceptance | 186 |
| cdc-runtime | 50 |
| ci-only | 345 |
| comparative-evaluation | 66 |
| demo-only | 30 |
| development-only | 75 |
| generated-only | 13 |
| initial-setup | 12 |
| isolated-poc | 400 |
| legacy-compatibility | 2 |
| operations | 187 |
| recovery | 4 |
| standard-runtime | 89 |

### プロファイルと起点候補

- プロファイル (宣言なし): 定義82件
- プロファイル accelerator: 定義1件
- プロファイル cdc-control-diagnostics: 定義2件
- プロファイル cdc-infrastructure: 定義2件
- プロファイル distributed: 定義2件
- プロファイル distributed-check: 定義1件
- プロファイル generic-cdc-e2e: 定義2件
- プロファイル opcua: 定義2件
- プロファイル reader: 定義1件
- プロファイル sail: 定義1件
- プロファイル stream: 定義2件
- プロファイル telemetry: 定義3件
- プロファイル timeseries: 定義1件
- プロファイル tools-metrics: 定義1件
- shell: 追跡済み起点候補21件
- ci: 追跡済み起点候補78件
- compose: 追跡済み起点候補2件
- dockerfile: 追跡済み起点候補3件

複数の宣言を持つ定義はプロファイル別に重複します。変数の実値、未解決の起点、実際の起動状況は数えていません。

## 外部製品と比較の根拠

| 製品 | 責務 | 配布条件・確認先 | 評価結果・次の判断 |
| --- | --- | --- | --- |
| 設備テレメトリの隔離受入 | 合成OPC UA、Modbus、MQTTの収集・転送・永続状態を分離して確かめる。 | 一次資料で要確認・[参照](../../docs/operations/TELEMETRY.md) | 合成プロトコルごとの受入と10,001件連続送信・停止復帰の記録。 再評価: 対象プロトコル、復帰条件、バッファや保持を変更するとき。 |
| [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/) | 任意の通知配送。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Apache DataFusion Ballista](https://datafusion.apache.org/ballista/) | 隔離したSchedulerとExecutorによる分散SQL。 | Apache-2.0・[参照](../../docs/testing/EVALUATION.md) | 合計10を返す単一プロジェクト合成試験。 再評価: 複数ホスト、途中停止、再作成、分散コストを確認する |
| [Blackbox Exporter](https://github.com/prometheus/blackbox_exporter) | 疎通試験のExporter。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [cAdvisor](https://github.com/google/cadvisor) | 任意のコンテナメトリクス。ホスト境界に注意。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [cloudflared](https://github.com/cloudflare/cloudflared) | 外部公開の任意トンネル。外部DNS／認証と区別。 | Apache-2.0・[参照](../../docs/setup/CLOUDFLARE.md) | 比較資産としては未分類。 |
| [Apache DataFusion Comet](https://datafusion.apache.org/comet/) | Spark実行プランとComet演算子を比較。 | Apache-2.0・[参照](../../docs/testing/EVALUATION.md) | 合成Parquet合計5,050とComet演算子を確認した記録。 再評価: 業務SQLとSpark／JVMの版を固定して計画・結果・故障を検証する |
| [Apache DataFusion](https://datafusion.apache.org/) | DuckDBと業務SQL・Parquetを比較する。 | Apache-2.0・[参照](../../docs/testing/EVALUATION.md) | 合成件数3・平均23.5、別の業務20表照合記録あり。 再評価: 同じ型付きSilverと隔離出力で性能・計算一致を再試験する |
| [Debezium](https://debezium.io/) | 外部DBの変更取得。専用Connect構成へ固定版を組み込む。 | Apache-2.0・[参照](../../docs/testing/CDC-CI.md) | 比較資産としては未分類。 |
| [DuckDB](https://duckdb.org/) | 内蔵の分析SQL。別置きの公式UIは別資産。 | MIT・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [公式 DuckDB UI](https://duckdb.org/docs/stable/core_extensions/ui) | 公開済みデータへの読み取り専用の公式UI。 | UI資材の同梱ライセンス確認先は隔離PoC文書・[参照](../../docs/testing/DUCKDB-OFFICIAL-UI.md) | 公式UIのSQL・EXPLAIN・Notebook復元、入口境界の合成受入記録。 再評価: 権限と配備先ネットワーク、任意のLAN公開、チャート要件を別に確認する |
| [Gitleaks](https://gitleaks.io/) | リポジトリ差分の機微情報検査。 | MIT・[参照](../../docs/testing/CI.md) | 比較資産としては未分類。 |
| [Grafana OSS](https://grafana.com/licensing/) | 監視ダッシュボード。 | AGPL-3.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [GreptimeDB](https://docs.greptime.com/) | InfluxDBと対応する時系列の保存・SQL比較。 | Apache-2.0（固定版・同梱条件は確認待ち）・[参照](../../docs/testing/EVALUATION.md) | 合成3点で平均23.5・最新24.5。保持・復旧は別の試験記録。 再評価: 保持、再送、復元と負荷を同条件で比較する |
| [Apache Iceberg／PyIceberg](https://iceberg.apache.org/) | 表形式とPython経由のメタデータ・ファイル操作。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [InfluxDB 3 Explorer](https://docs.influxdata.com/influxdb3/explorer/) | 任意の時系列閲覧。Coreとは別の配布条件。 | 専用Software License Agreement（配布イメージ同梱）・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [InfluxDB 3 Core（隔離インスタンス含む）](https://docs.influxdata.com/influxdb3/core/) | 運用補助と、標準の永続領域を共有しない時系列比較。 | MIT OR Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 時系列比較記録あり。保持・復旧はデータサイズや配備先に依存。 再評価: 連続書込・別ボリューム復元、共有しないことを確認する |
| [Kafbat UI](https://github.com/kafbat/kafka-ui) | 専用ブローカー向けの隔離閲覧候補。標準外。 | Apache-2.0・[参照](../../docs/testing/CDC-UI.md) | 比較資産としては未分類。 |
| [Apache Kafka](https://kafka.apache.org/) | 専用CDCブローカーと隔離試験。 | Apache-2.0・[参照](../../docs/testing/CDC-CI.md) | 比較資産としては未分類。 |
| [Lakekeeper](https://docs.lakekeeper.io/) | Iceberg RESTカタログ。移行と稼働を分離。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [marimo](https://docs.marimo.io/) | 読み取り対象を限定したノートブック例示。 | Apache-2.0・[参照](../../examples/marimo/README.md) | 比較資産としては未分類。 |
| [Eclipse Mosquitto](https://mosquitto.org/) | 合成MQTTの取込口。 | EPL-2.0 OR EDL-1.0・[参照](../../docs/operations/TELEMETRY.md) | 合成イベントの連続送信・停止復帰記録あり。 再評価: 読取ACLと停止復帰を独立ゾーンで再検証する |
| [NGINX](https://nginx.org/en/) | 読み取り経路、疎通、UI入口のプロキシ。 | BSD-2-Clause・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Nisshi](https://docs.nisshi.io/) | 隔離テレメトリのKafka互換比較。標準外。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 代替の隔離バッファ構成を記録。採用は未確定。 再評価: 再起動、互換性、永続状態を比較する |
| [Node Exporter](https://github.com/prometheus/node_exporter) | 任意のホストメトリクス。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [OpenObserve OSS](https://github.com/openobserve/openobserve) | 運用ログ／メトリクスの任意調査。 | AGPL-3.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [pgAdmin 4](https://www.pgadmin.org/) | CDC制御DBをreaderで確認する任意の診断UI。内部のUI設定は専用volumeで、CDCの永続状態ではない。 | PostgreSQL License・[参照](../../infra/cdc_control/README.md) | 比較資産としては未分類。 |
| [PostgreSQL](https://www.postgresql.org/) | 既存の同じインスタンスがLakekeeper DBと独立したCDC制御DBを担う。別DB・ロールに分離し、CDC原本や業務行は入れない。 | PostgreSQL License・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Prometheus](https://prometheus.io/) | 監視対象の時系列収集。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Python](https://www.python.org/) | 処理、スクリプト、受入の実行基盤。 | PSF License・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Redpanda Community](https://docs.redpanda.com/streaming/current/get-started/licensing/overview/) | Kafka互換の隔離比較ブローカー。権利条件からOSSの一括分類対象外。 | 専用Community Edition License（26.3.1、OSSとは区別）・[参照](../../docs/reference/REFERENCES.md) | ストリームとテレメトリ比較記録あり。配布条件はKafkaと異なる。 再評価: 互換性、復旧、費用・組織配布条件を再評価する |
| [Rill](https://docs.rilldata.com/) | 合成Goldのダッシュボード例示。 | Apache-2.0・[参照](../../examples/rill/README.md) | 比較資産としては未分類。 |
| [RisingWave](https://risingwave.com/) | Kafkaの現在値とIcebergへの反映を比較する。標準CDCの置換ではない。 | Apache-2.0（固定版・同梱条件は確認待ち）・[参照](../../docs/testing/EVALUATION.md) | 現在値試験でP1のrevision 20、cycle 14.25。更新・削除は別試験。 再評価: Icebergの更新と復旧を同じ出力契約で再評価する |
| [RustFS](https://docs.rustfs.com/) | S3互換の保存先をSeaweedFSと隔離比較。 | Apache-2.0・[参照](../../docs/testing/EVALUATION.md) | 2 GiBの原本照合とワーカー中断試験の記録。書き込み性能の一般保証ではない。 再評価: 復元・中断および同一バージョンで原本・メタデータを照合する |
| [Sail](https://github.com/lakehq/sail) | Spark Connect互換SQLを合成データで測る。 | Apache-2.0（固定版・同梱条件は確認待ち）・[参照](../../docs/testing/EVALUATION.md) | P1の14.25を採用し、削除行と型不正を区別する試験。 再評価: 同じCPU・起動条件で再計測し、SQL互換性も確認する |
| [SeaweedFS](https://github.com/seaweedfs/seaweedfs) | 標準のS3互換オブジェクト保存先。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Microsoft SQL Server](https://learn.microsoft.com/sql/) | 対応する変更データと隔離受入の取得元。 | Microsoft配布条件。OSSとは別。・[参照](../../docs/setup/SOURCES.md) | 比較資産としては未分類。 |
| [SQLite](https://sqlite.org/) | 導入時のファイル型取込と隔離試験の入力。 | パブリックドメイン（上流）・[参照](../../docs/setup/SOURCES.md) | 比較資産としては未分類。 |
| [Streamlit](https://docs.streamlit.io/) | 任意の表形式データ閲覧機能。 | Apache-2.0・[参照](../../docs/reference/REFERENCES.md) | 比較資産としては未分類。 |
| [Telegraf](https://docs.influxdata.com/telegraf/) | 合成設備プロトコルの収集。 | MIT・[参照](../../docs/operations/TELEMETRY.md) | 署名・暗号化、読み取り、変換、欠測を個別に確認する手順あり。 再評価: 対象計測器の読取専用権限と欠測を合成で確認する |
| [Trivy](https://trivy.dev/) | コンテナ・依存の脆弱性検査。 | Apache-2.0・[参照](../../docs/testing/CI.md) | 比較資産としては未分類。 |
| [uv](https://docs.astral.sh/uv/) | 固定依存の環境構築。 | MIT OR Apache-2.0・[参照](../../docs/testing/CI.md) | 比較資産としては未分類。 |
| [Vector](https://vector.dev/) | 合成信号の変換・転送・一時バッファ。 | MPL-2.0・[参照](../../docs/operations/TELEMETRY.md) | 再送・欠測と長期保存の責務分離を記録。 再評価: バッファ満杯、再送、復旧時の順序と保存境界を照合する |

## 優先レビュー

以下は確定した削除・変更一覧ではありません。

- `scripts/cdc_infrastructure_local.py`: ローカル隔離のConnectプローブを管理し、自身で作成した専用コンテナと付属ボリュームを終了時に破棄する。 [運用資料](../../docs/testing/CDC-CI.md)
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.pgadmin.generic-cdc-e2e.yaml#cdc-control-pgadmin
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.pgadmin.generic-cdc-e2e.yaml#generic-pgadmin-probe
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.services.generic-cdc-e2e.yaml#generic-broker
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.services.generic-cdc-e2e.yaml#generic-connect
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.services.generic-cdc-e2e.yaml#generic-sqlserver
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.trino.generic-cdc-e2e.yaml#storage
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.trino.generic-cdc-e2e.yaml#trino-generic-cdc
- 関連先が要確認: compose-service:tests/integration/generic_cdc/compose.trino.generic-cdc-e2e.yaml#trino-readback

- 呼出候補なし: 225件。孤立とは断定しません。
- 明示の旧互換パス: 2件。未使用だけでは追加しません。
- 影響・秘密境界・維持の採否が未確認の項目はJSONで追跡します。

## 全追跡資産

テーブルはファイルの分類候補です。サービス・CIジョブ・外部製品、入口、候補依存、版と境界の詳細は機械可読正本にあります。

### .github（21件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `.github/actions/setup-pinned-uv/action.yml` | configuration | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/alerting.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/archive-multipart.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/cdc-infrastructure.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/cdc-ui.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/duckdb-ui.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/edge.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/evaluation.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/generic-cdc-e2e.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/iceberg-interoperability.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/influx-local.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/native.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/observability.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/postgresql.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/recovery.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | high |
| `.github/workflows/renovate.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/rustfs.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/sqlite.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/sqlserver.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/telemetry.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |
| `.github/workflows/validate.yml` | ci-pipeline | 静的チェック、隔離受入または依存更新のワークフローを定義する。 | medium |

### contracts（3件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `contracts/native/contract-lock.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `contracts/native/data-products.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `contracts/native/sensor-event-v1.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |

### deploy（8件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `deploy/monitoring/compose.alerting.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |
| `deploy/monitoring/compose.host-metrics.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |
| `deploy/network/compose.cloudflare.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |
| `deploy/operations/compose.cdc-control-pgadmin.yaml` | configuration | 既存PostgreSQLへの内部接続だけを追加し、任意の診断UIをループバックに置く。 | high |
| `deploy/operations/compose.gui.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |
| `deploy/operations/compose.influx.local.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |
| `deploy/operations/compose.tools.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |
| `deploy/sources/compose.cdc.yaml` | configuration | 監視・公開境界・閲覧・CDCなどの任意の配備差分を定義する。 | high |

### docs（62件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `docs/DOCUMENTATION-MANIFEST.md` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/architecture/ARCHITECTURE.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/architecture/DESIGN.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/architecture/GOLD-OUTBOX.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/architecture/REPOSITORY-SOFTWARE-CATALOG.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/architecture/ROADMAP.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/documentation-manifest.json` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/monitoring/MONITORING.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/monitoring/OBSERVABILITY.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/data-browser-demo.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/foundation-r-overview.html` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/foundation-r-overview.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/foundation-r-structure.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/iceberg-LICENSE.txt` | vendored-third-party | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/iceberg-NOTICE.txt` | vendored-third-party | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/iceberg-metadata.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/marimo-factory-demo.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/openobserve-runtime.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/operations-portal.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/rill-production-demo.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/native/images/runtime-demo.png` | generated-artifact | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/operations/GENERIC-CDC.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/operations/GUI.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/operations/OPERATIONS.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/operations/SHIFT-REPORT.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/operations/TELEMETRY.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/operations/TOOLS.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/presentation/PRESENTATION.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/presentation/index.html` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/presentation/slides.css` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/presentation/slides.js` | browser-runtime | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reference/API.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reference/REFERENCES.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reports/repository-inventory-evidence.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reports/repository-software-catalog.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reports/repository-software-catalog.schema.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/cdc-infrastructure.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/cdc-self-contained-acceptance.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/cdc-self-contained-adr.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/cdc-self-contained-design.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/cdc-self-contained-threat-model.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/updates-2026-12-03.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/updates-2026-12-04.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/zero-trust-compose-access-matrix.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/zero-trust-compose-adr.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/zero-trust-compose-gap-analysis.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/zero-trust-compose-inventory.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/zero-trust-compose-threat-test.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/reviews/zero-trust-compose-wan-recovery.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/setup/CDC-CONFIGURATION.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/setup/CLOUDFLARE.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/setup/COMPANY.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/setup/COMPOSE-MODES.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/setup/SOURCES.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/setup/START.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/ACCEPTANCE.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/CDC-CI.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/CDC-SHADOW.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/CDC-UI.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/CI.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/DUCKDB-OFFICIAL-UI.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `docs/testing/EVALUATION.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |

### evaluation（33件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `evaluation/__init__.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/ballista.Dockerfile` | configuration | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/ballista.lock` | repository-metadata | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/ballista_check.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/business_parity.in` | configuration | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/business_parity.lock` | repository-metadata | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/business_parity.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/comet.Dockerfile` | configuration | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/comet_smoke.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/compute.lock` | repository-metadata | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/compute.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/current_state.sql` | first-party-data-processing | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/greptime.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/parquet_benchmark.lock` | repository-metadata | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/parquet_benchmark.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/parquet_benchmark_reference.json` | generated-artifact | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/risingwave.toml` | configuration | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/sail.Dockerfile` | configuration | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/sail.lock` | repository-metadata | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/stream-events.jsonl` | configuration | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/stream.sql` | first-party-data-processing | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/telemetry-wire.sql` | first-party-data-processing | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/telemetry/mosquitto.conf` | configuration | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/mqtt.acl` | unknown-review-required | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/opcua.Dockerfile` | configuration | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/opcua.toml` | configuration | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/opcua_simulator.py` | first-party-application | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/requirements-opcua.lock` | repository-metadata | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/requirements-opcua.txt` | configuration | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/telegraf.toml` | configuration | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/telemetry/vector.toml` | configuration | 合成設備信号の入力、変換、バッファまたは読取権限を照合する。 | medium |
| `evaluation/timeseries_compare.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |
| `evaluation/typed_gold_benchmark.py` | first-party-application | 合成入力で別エンジンの互換性、処理結果または測定条件を比較する。 | medium |

### examples（29件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `examples/ai/gold_client.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/ai/mcp_server.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/ai/native_tools.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/ai/requirements-mcp.lock` | repository-metadata | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/ai/requirements-mcp.txt` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/ai/requirements.lock` | repository-metadata | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/ai/requirements.txt` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/deployment/operator-assessment.synthetic.json` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/.gitignore` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/README.md` | documentation | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/browser_smoke.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/compose.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/make_fixture.py` | first-party-operations | Marimo例示で使う合成データを用意する。 | medium |
| `examples/marimo/nginx.conf` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/notebook/approved_gold.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/notebook/daily_production.sql` | first-party-data-processing | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/notebook/factory.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/marimo/notebook/smoke_schema.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/.gitignore` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/README.md` | documentation | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/analytics.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/browser_smoke.py` | first-party-application | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/compose.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/nginx.conf` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/prepare_duckdb.py` | first-party-application | Rill隔離例示用のDuckDB入力を準備する。 | medium |
| `examples/rill/project/connectors/gold_snapshot.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/project/dashboards/factory_explore.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/project/dashboards/production_kpis.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |
| `examples/rill/project/rill.yaml` | configuration | 標準配備とは別に、合成入力と専用入口で連携方式を例示する。 | medium |

### infra（53件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `infra/cdc-infrastructure/config/examples/cdc-namespace-example.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/examples/cdc-namespace-existing.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/examples/cdc-operator-example.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/examples/generic-cdc-tables-minimal.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/examples/generic-cdc-tables-multiple.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/schema/cdc-namespace-v1.schema.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/schema/cdc-operator-v1.schema.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/config/schema/generic-cdc-tables-v1.schema.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/connect.Dockerfile` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/fedora-reviewed-rpms.json` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/fedora-rpms.lock` | repository-metadata | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/images.lock.json` | repository-metadata | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/kafka.Dockerfile` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/private-sql-check.sh` | first-party-application | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/site.env.example` | configuration | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-infrastructure/verify-fedora-rpms.sh` | first-party-application | CDCの専用Kafka／Connectイメージ、供給網検証、設定契約または配置を支える資産。 | high |
| `infra/cdc-ui/image.lock.json` | repository-metadata | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/cdc-ui/ingress-operator.conf` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/cdc-ui/ingress-read-only.conf` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/cdc-ui/ingress.conf` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/cdc/generic_contract.py` | first-party-orchestrator | Kafka配送位置に基づくイベント識別と、Debeziumイベントの共通契約を扱う。 | high |
| `infra/cdc/generic_kafka.py` | first-party-orchestrator | Kafkaの実体識別、配送位置、同期コミットを扱う。 | high |
| `infra/cdc/generic_replay.py` | first-party-orchestrator | 保存済みの配送原本を選定契約と照合し、対象を限定して再処理する。 | high |
| `infra/cdc/generic_runtime.py` | first-party-orchestrator | Icebergの確定、PostgreSQLの進捗、Kafkaの同期コミットの順序を管理する。 | high |
| `infra/cdc/generic_storage.py` | first-party-orchestrator | Raw・Bronze・QuarantineのIceberg追記と確定結果の照合を扱う。 | high |
| `infra/cdc_control/001_schema.sql` | first-party-data-processing | CDC専用の制御メタデータのスキーマと権限を定義する。 | high |
| `infra/cdc_control/README.md` | documentation | 既存PostgreSQLの独立CDC DBで配送位置・世代・障害証跡を管理する。 | high |
| `infra/cdc_control/__init__.py` | first-party-application | 既存PostgreSQLの独立CDC DBで配送位置・世代・障害証跡を管理する。 | high |
| `infra/cdc_control/admin.py` | first-party-application | 既存PostgreSQL内のCDC専用DB・ロール・接続境界を明示的に初期化する。 | high |
| `infra/cdc_control/backup.py` | first-party-application | 制御状態を論理退避し、既存本番データを上書きせず空の範囲へ復元する。 | high |
| `infra/cdc_control/backup_cli.py` | first-party-application | CDC専用DBの論理退避と空の復旧先への復元を支える。 | high |
| `infra/cdc_control/config.py` | first-party-application | 既存PostgreSQLの独立CDC DBで配送位置・世代・障害証跡を管理する。 | high |
| `infra/cdc_control/model.py` | first-party-application | 既存PostgreSQLの独立CDC DBで配送位置・世代・障害証跡を管理する。 | high |
| `infra/cdc_control/reconcile.py` | first-party-application | 既存PostgreSQLの独立CDC DBで配送位置・世代・障害証跡を管理する。 | high |
| `infra/cdc_control/store.py` | first-party-application | 所有世代を照合し、CDCの位置・バッチ状態・障害などのメタデータを更新する。 | high |
| `infra/duckdb-ui/Dockerfile` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/duckdb-ui/nginx.conf` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/duckdb-ui/relay.py` | first-party-application | 公式UIの固定済みブラウザー資材をローカル境界で中継する。 | high |
| `infra/duckdb-ui/start-ingress.sh` | first-party-application | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/duckdb-ui/start.py` | first-party-application | 差し替えない公式DuckDB UIと実行境界を用意する。 | high |
| `infra/influx/Dockerfile` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/openobserve/Dockerfile` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/openobserve/entrypoint.sh` | first-party-application | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/openobserve/health.sh` | first-party-application | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/postgresql/gosu-rebuild.Dockerfile` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/proxy/empty-ca.pem` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/proxy/install_ca.py` | first-party-application | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/proxy/uv_sync.py` | first-party-application | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/source/postgresql-tables.example.json` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/source/requirements-postgresql.in` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/source/requirements-postgresql.lock` | repository-metadata | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/source/sqlite-tables.example.json` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |
| `infra/source/sqlserver-tables.example.json` | configuration | コンテナ、接続設定、依存ロックを組み合わせる。 | high |

### medallion（4件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `medallion/01_silver.sql` | first-party-data-processing | Bronze由来の記録をSilver・隔離結果・Goldの契約に従って変換する。 | high |
| `medallion/02_quarantine.sql` | first-party-data-processing | Bronze由来の記録をSilver・隔離結果・Goldの契約に従って変換する。 | high |
| `medallion/03_gold.sql` | first-party-data-processing | Bronze由来の記録をSilver・隔離結果・Goldの契約に従って変換する。 | high |
| `medallion/sources.json` | configuration | Bronze由来の記録をSilver・隔離結果・Goldの契約に従って変換する。 | high |

### monitoring（25件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `monitoring/__init__.py` | first-party-application | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/alertmanager-scrape.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/alertmanager.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/alerts.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/blackbox.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/dashboards/runtime.json` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/gui-targets/gui.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/prometheus-alerting.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/prometheus.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/provisioning/dashboards/lakehouse.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/provisioning/datasources/prometheus.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/core/targets/core.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/collectors.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/host-exporter-web.example.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/host-metrics-rules.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/host-metrics-scrape.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/host-targets.example.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/host-vms.json` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/infrastructure.json` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/hosts/lakehouse-node-exporter.service` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/openobserve/__init__.py` | first-party-application | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/openobserve/client.py` | first-party-application | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/openobserve/dashboards/applications.json` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/openobserve/dashboards/host-vms.json` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |
| `monitoring/tools-targets.yml` | configuration | メトリクス収集、疎通、ダッシュボードまたは通知を定義する。 | medium |

### native（44件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `native/Dockerfile` | configuration | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/Dockerfile.configured` | configuration | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/__init__.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/api.py` | first-party-application | サービス受付と状態のAPI境界。公開世代の読取と更新用の入口を区別する。 | high |
| `native/archive.py` | first-party-application | 原本と格納先の契約をつなぐ。 | high |
| `native/archive_uploads.py` | first-party-application | 原本のアップロード状態、再試行、照合を扱う。 | high |
| `native/catalog_audit.py` | first-party-application | カタログの状態を検査し、異常を区別して報告する。 | high |
| `native/catalog_objects.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/catalog_schema.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/cdc.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/check_contracts.py` | first-party-application | 版管理されたネイティブ契約を照合する。 | high |
| `native/edge/Dockerfile` | configuration | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/cloud_status.py` | first-party-application | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/gateway.py` | first-party-application | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/outbox.py` | first-party-application | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/policy.example.json` | configuration | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/r2.py` | first-party-application | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/requirements-r2.lock` | repository-metadata | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/edge/requirements.lock` | repository-metadata | Goldの外部接続用境界、送信ポリシー、Outboxや外部ストレージを管理する。 | high |
| `native/engine.py` | first-party-application | DuckDBで業務SQLを計算し、処理結果とGold公開世代を管理する。 | high |
| `native/gui/Dockerfile` | configuration | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/gui/app.py` | first-party-application | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/gui/lakehouse-proxy.conf` | configuration | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/gui/nginx.conf` | configuration | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/gui/requirements.in` | configuration | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/gui/requirements.lock` | repository-metadata | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/gui/theme.toml` | configuration | 公開データを閲覧するUIと読み取り用のプロキシ設定。 | medium |
| `native/http_client.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/intake/spool.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/kafka-settings.example.json` | configuration | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/landing.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/lineage.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/network/health-relay.conf` | configuration | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/network/read-api.conf` | configuration | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/openapi.json` | generated-artifact | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/private_files.py` | first-party-application | 設定や認証に関わるファイルの読み込み境界。 | high |
| `native/requirements.in` | configuration | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/requirements.lock` | repository-metadata | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/sensor.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/sensor_contract.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/shift_report.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/source_files.py` | first-party-application | 受け付ける入力ファイルとその境界を扱う。 | high |
| `native/sql_status.py` | first-party-application | 標準レイクハウスの取込、契約、保存、計算、公開または読取を構成する。 | high |
| `native/storage.py` | first-party-application | データ保存先へのI/Oとコネクションを扱う。 | high |

### operations（11件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `operations/__init__.py` | first-party-application | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/backup/backup-native.py` | first-party-operations | 標準ネイティブ資産のバックアップを一時名で作成し、完了後に正式名へ変更する。 | high |
| `operations/backup/native_restore_tar.py` | first-party-operations | 復元に渡すアーカイブを扱う。復元先の既存データとの境界は運用手順で確認する。 | high |
| `operations/monitoring/__init__.py` | first-party-application | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/monitoring/verify_openobserve.py` | first-party-application | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/portal/nginx.conf` | configuration | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/portal/web/index.html` | configuration | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/portal/web/portal.css` | configuration | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/portal/web/portal.js` | browser-runtime | 運用サービスへの案内画面をブラウザーで構成する。 | medium |
| `operations/portal/web/services.json` | configuration | 運用ポータルまたは監視確認。運用対象の起動権限とは分離する。 | medium |
| `operations/portal/web/status.js` | browser-runtime | 定義済みの疎通表示をブラウザーで更新する。 | medium |

### poc（22件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `poc/README.md` | documentation | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/__init__.py` | first-party-application | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/01-bronze-row-counts.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/02-silver-row-counts.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/03-quarantine-row-counts.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/04-factory-daily-measures-avoid-join-multiplication.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/05-sales-partial-and-late-deliveries.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/06-latest-revision-wins-once.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/07-late-arrival-belongs-to-original-event-date.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/08-invalid-original-value-remains-inspectable.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/09-production-totals.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/checks/10-sales-totals.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/compose.cdc.ui.yaml` | configuration | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/compose.diagnostics.yaml` | configuration | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/compose.yaml` | configuration | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/diagnostic-servers.conf` | configuration | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/expected-demo.json` | configuration | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/sqlserver/sqlserver_demo.py` | first-party-application | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/sqlserver/sqlserver_safety.sql` | first-party-data-processing | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |
| `poc/sqlserver/writer_legacy_delegation.sql` | first-party-data-processing | 旧デモ用SQL Server権限契約を明示的に再現する。通常経路の既定ではない。 | high |
| `poc/sqlserver/writer_legacy_policy.sql` | first-party-data-processing | 旧デモ用SQL Server権限契約を明示的に再現する。通常経路の既定ではない。 | high |
| `poc/verification.py` | first-party-application | 固定した合成データのデモと診断。標準配備の採用扱いにはしない。 | medium |

### samples（3件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `samples/README.md` | documentation | 再現可能な合成データと例示シナリオを生成・定義する。 | low |
| `samples/generate-demo.py` | first-party-operations | デモ専用の合成入力を生成する。 | low |
| `samples/source_scenarios.py` | first-party-application | 再現可能な合成データと例示シナリオを生成・定義する。 | low |

### scripts（23件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `scripts/cdc_config_layout.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_config_placement.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_infrastructure.py` | first-party-orchestrator | 専用インフラの資産・名前空間を照合し、運用コマンドをまとめる。 | high |
| `scripts/cdc_infrastructure_images.py` | first-party-orchestrator | 専用イメージの版と供給網証跡を扱う。 | high |
| `scripts/cdc_infrastructure_local.py` | first-party-orchestrator | ローカル隔離のConnectプローブを管理し、自身で作成した専用コンテナと付属ボリュームを終了時に破棄する。 | high |
| `scripts/cdc_infrastructure_records.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_namespace_config.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_operator_config.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_pgadmin_loopback.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_table_config.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_topic_layout.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_ui.py` | first-party-orchestrator | CDC構成、版、サービス識別、入力契約または専用リソースを照合・管理する。 | high |
| `scripts/cdc_ui_scan.py` | first-party-orchestrator | 固定したUI候補イメージの供給網検査を支援する。 | high |
| `scripts/collect_repository_inventory.py` | first-party-operations | tracked fileを静的に集計し、設定値を除外した証跡を出力する。 | high |
| `scripts/extract-postgresql.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/extract-sqlite.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/extract-sqlserver.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/landing_contract.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/mark-ready.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/raw_file_input.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/sql_batch_worker.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/sql_snapshot.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |
| `scripts/sqlserver_batch.py` | first-party-application | SQL行、素材ファイル、準備済み入力などの取込境界を支える。 | high |

### setup（10件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `setup/__init__.py` | first-party-operations | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |
| `setup/cdc_setup.py` | first-party-operations | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |
| `setup/compose_assessment.py` | first-party-operations | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |
| `setup/compose_capacity.py` | first-party-operations | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |
| `setup/compose_plan.py` | first-party-operations | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |
| `setup/configure_openobserve.py` | first-party-operations | OpenObserve用設定を反映する。 | high |
| `setup/initialize_platform.py` | first-party-operations | 非公開設定とlandingを初期化する。設定は排他的に新規作成し、失敗時に自身の途中ファイルを破棄する。 | high |
| `setup/initialize_tools.py` | first-party-operations | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |
| `setup/preflight.py` | first-party-operations | セットアップ前に接続や構成条件を確認する。配備の代替ではない。 | high |
| `setup/sqlserver/requirements.txt` | configuration | 初期化・容量／権限の事前検査・配置計画を運用環境から分ける。 | high |

### tests（228件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `tests/cdc_adapters/requirements.in` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/cdc_adapters/requirements.lock` | repository-metadata | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/cdc_adapters/test_generic_cdc_adapters.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/compose/compose.duckdb-ui.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/compose/compose.evaluation.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/compose/compose.observability.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/compose/compose.storage.rustfs.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/compose/compose.telemetry.nisshi.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/compose/compose.telemetry.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/alerting/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/alerting/compose.fixture.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/alerting/endpoint.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/alerting/routing.yml` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/cdc_ui/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/cdc_ui/compose.broker.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/compose_images.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/duckdb-ui/browser.mjs` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/duckdb-ui/fixture.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/duckdb-ui/package-lock.json` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/duckdb-ui/package.json` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/compose.fixture.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/jwks_fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/live_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/r2_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/r2_wire_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/edge/run_live.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/factory/__init__.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/factory/influx_equipment_fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/factory/influx_local_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/10-create.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/20-stream.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/25-nullable-column.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/30-expand.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/40-expand-stream.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/acceptance_plan.txt` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/commit_fault.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/commit_readback.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/compose.pgadmin.generic-cdc-e2e.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/compose.services.generic-cdc-e2e.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/compose.trino.generic-cdc-e2e.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/control_backup_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/control_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/edge_isolation.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/fault_assertions.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/generic-cdc-tables-expanded.json` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/generic-cdc-tables-initial.json` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/hosted_stage.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/iceberg_identity.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/initial_status.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/kafka_fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/kafka_readback.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/pgadmin_browser.mjs` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/pgadmin_db_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/pgadmin_status.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/pgadmin_tls_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/pgadmin_wrong_cert.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/prepare_services.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/replay_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/restore_observer.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/generic_cdc/run.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/silver_views.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_empty_group.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_fault_assertions.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_final_uniqueness.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_hosted_wiring.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_iceberg_identity.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_initial_snapshot.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_initial_status.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_nullable_fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_pgadmin_db_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_pgadmin_status.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_pgadmin_tls_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_poc_workflow_contract.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_restore_capacity.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_restore_observer.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/test_silver_views.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/generic_cdc/trino_readback.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/.dockerignore` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/compose.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/create_env.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/readback.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/reader.Dockerfile` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/requirements-runner.lock` | repository-metadata | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/requirements-runner.txt` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/iceberg/upsert.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/.dockerignore` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/compose.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/requirements.lock` | repository-metadata | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/rtu/.dockerignore` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/rtu/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/rtu/compose.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/rtu/rtu.Dockerfile` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/rtu/rtu_fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/simulator.Dockerfile` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/simulator.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/modbus/telegraf.toml` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/archive_multipart_unit.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/catalog_objects.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/compose.archive-multipart.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/compose.broker.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/data_browser.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/explorer_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/gold_admission.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/gold_stream.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/influx_check.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/mcp_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/monitoring_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/network_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/runtime_boundary.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/rustfs_archive.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/rustfs_storage.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/snapshot_evidence.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/standard_poc.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/tools_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/native/worker_shutdown.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/observability/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/observability/host-rules.test.yml` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/postgresql/check_apply.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/postgresql/check_source.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/postgresql/compose.fixture.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/postgresql/run.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/postgresql/source.sql` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/recovery/compose.fixture.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/recovery/run.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlite/check_apply.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlite/check_source.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/SqlTlsHostnameProbe.java` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/cdc_contract_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/cdc_fedora_reviewed_lock.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/cdc_gate_diagnostics.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/cdc_infrastructure_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_age.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_evidence.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_fedora.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_handoff.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_image_gate.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_images.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_rest_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_secret_gate.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_transport.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_infrastructure_uid_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | high |
| `tests/integration/sqlserver/cdc_namespace_fixture.json` | test-fixture | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/cdc_poc_runtime_images.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/cdc_table_selection_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/requirements.lock` | repository-metadata | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/run.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/verify-kafka-apk.sh` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/sqlserver/writer_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/telemetry/acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/integration/telemetry/compose.opcua.yaml` | configuration | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_ai_gold_client.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_archive_uploads.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_backup_native_restore.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_config_layout.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_config_placement.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_control_store.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_gate_diagnostics.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_host_uid_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_handoff.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_image_gate.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_images.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_local.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_records.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_rest_probe.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_infrastructure_secret_gate.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_namespace_config.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_namespace_runtime.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_native_entry.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_observe_selection.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_operator_config.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_pgadmin_loopback.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_poc_runtime_images.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_restore_reconcile.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_selection_update.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_table_config.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_topic_layout.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_topic_reconciliation.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_ui.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_ui_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_cdc_ui_scan.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_check_source.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_ci_sources.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_ci_trigger_policy.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_collect_repository_inventory.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_compose_assessment.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_compose_capacity.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_compose_plan.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_deployment_boundary.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_documentation.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_duckdb_official_ui.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_edge_cloud_status.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_edge_outbox.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_explorer_proxy.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_explorer_reference_version.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_extract_postgresql.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_extract_sqlserver.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_generate_demo.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_generic_cdc_core.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_generic_cdc_replay.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_image_security_scan.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_influx_equipment_fixture.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_influx_local_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_install_ca.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_intake_spool.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_kafka_apk_gate.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_local_influx.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_native_data_product_contract.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_observability_acceptance.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_preflight.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_raw_file_input.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_release_lineage.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_repository_catalog.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_shell_examples.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_shift_report.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_source_scenarios.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_sql_batch_worker.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_sqlserver_batch.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |
| `tests/test_sqlserver_demo.py` | first-party-acceptance | テスト、固定fixture、構成受入または専用CIの合成環境を支える。 | medium |

### tools（8件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `tools/docs/documentation.py` | first-party-application | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |
| `tools/docs/export-docs.py` | first-party-operations | 版管理された説明文書から成果物を書き出す。 | medium |
| `tools/docs/repository-catalog-notes.json` | configuration | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |
| `tools/docs/repository_catalog.py` | first-party-application | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |
| `tools/docs/shell_examples.py` | first-party-application | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |
| `tools/quality/check-source.py` | first-party-application | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |
| `tools/quality/check_ci_sources.py` | first-party-application | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |
| `tools/quality/image-security-scan.py` | first-party-application | 静的な品質検査、供給網検査、文書生成を補助する。 | medium |

### ルート（13件）

| パス | 分類候補 | 責務候補 | リスク |
| --- | --- | --- | --- |
| `.dockerignore` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `.gitignore` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `.sqlfluff` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `.yamllint.yml` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `CONTRIBUTING.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `README.md` | documentation | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `compose.cdc.infrastructure.verified-tls.yaml` | configuration | 専用CDC接続のTLS構成差分。既存環境へ自動適用しない。 | high |
| `compose.cdc.infrastructure.yaml` | configuration | 標準と分離したKafka／Connectを選択したプロファイルで定義する。 | high |
| `compose.yaml` | configuration | 標準カタログ、保存、レイクハウス、監視を編成する。CDC専用ブローカーは含めない。 | high |
| `pyproject.toml` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `renovate.json` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `requirements-dev.lock` | repository-metadata | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
| `requirements-dev.txt` | configuration | 版管理される設定・記述または補助資産。個別の責務は一次資料で確認する。 | low |
