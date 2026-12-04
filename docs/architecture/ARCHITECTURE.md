# アーキテクチャと業務契約

<!-- doc-purpose:start -->
> **役割:** コンポーネントの役割と採用理由、業務契約と公開世代を確認します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** 実装を理解・変更するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [レイクハウスの設計思想](<DESIGN.md>) / [ファイル・SQL・Kafka・設備の入力契約](<../setup/SOURCES.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

```mermaid
flowchart LR
  F[外部ファイル生成・SQL抽出] --> Landing[landingとSHA-256完了印]
  Landing --> I[ファイル取込]
  I --> R[SeaweedFS S3 原本]
  I --> B[Iceberg Bronzeと台帳]
  K[外部Kafka / Debezium] --> C[任意のnative CDC consumer]
  C --> CR[Iceberg CDC Raw]
  C --> CB[Iceberg CDC Bronze]
  B --> D[DuckDBの業務変換]
  CB --> D
  R --> T[設備時系列の処理]
  T --> G
  D --> Q[SilverとQuarantine]
  D --> G[Goldと公開世代]
  G --> A[読取専用API]
  A --> L[LangChain]
  DB[PostgreSQL] --> LK[Lakekeeper REST Catalog]
  LK --> B
  LK --> G
  P[PrometheusとBlackbox] --> O[Grafana 稼働監視]
```

## 何を使い、なぜ選んだか

「受注の一部が出荷された」という行を例にすると、原本をSeaweedFSに保管し、Icebergで表の版を管理し、DuckDBで受注と出荷を結合します。利用者はGoldの集計をWeb画面やAPIで読みます。これらの役割を分けると、同じ原本から集計を作り直したり、計算方式を変えてもテーブルの保存形式を維持したりできます。[設計思想と運用への当てはめ](DESIGN.md)

| コンポーネント | Foundation Rでの役割 | 採用理由 |
| --- | --- | --- |
| DuckDB | 受注・出荷の結合、工場別日次集計、設備の1分窓など、Pythonワーカーの中でSQLを実行 | 分析処理を1台に収め、別のSQLサーバーやJVMの管理を省ける。定義済みの業務SQLの結果を合成データで照合できる。[DuckDBの設計](https://duckdb.org/why_duckdb) |
| Apache Arrow / PyArrow | DuckDBとPyIcebergの間で、列ごとの型を持つデータを受け渡す | 一時CSVを作る工程を省ける。日時や数値型を明示して渡せる。[Arrowの仕様](https://arrow.apache.org/docs/format/Columnar.html) |
| Parquet / Apache Iceberg | Parquetが行の実体を保存し、Icebergがその表の列、ファイル一覧、履歴を管理 | 開いた仕様で保存し、スナップショットIDで参照する表の版を特定できる。[Parquet](https://parquet.apache.org/docs/) · [Iceberg仕様](https://iceberg.apache.org/spec/) |
| PyIceberg | PythonでIceberg表を読み書きし、表のスナップショットを確定 | ArrowとRESTカタログを使って、書き込みまでPythonワーカーで完結できる。[PyIceberg](https://py.iceberg.apache.org/) |
| Lakekeeper | 表の所在と名前空間をIceberg REST Catalogとして提供 | Rust製のカタログで、JVMなしの標準構成からIcebergのRESTインターフェースを使える。[Lakekeeper](https://github.com/lakekeeper/lakekeeper) |
| PostgreSQL | Lakekeeperの表登録や倉庫設定など、カタログ状態を永続化 | Lakekeeperが採用する永続バックエンドをそのまま使える。移行ジョブを通常の起動から切り分けられる。[Lakekeeperの構成](https://docs.lakekeeper.io/) |
| SeaweedFS | S3互換の入口で原本とIcebergのデータ・メタデータファイルを保管 | Pythonとカタログから共通のS3インターフェースで使え、試験用の単一VMに配置できる。[SeaweedFS](https://github.com/seaweedfs/seaweedfs) |
| Pythonのワーカー、HTTP API、CLI | 取込、業務変換、公開、Gold読取を定義済みの操作として提供 | 各操作をテストやCLIから同じ入口で実行できる。処理の実行権限と閲覧権限を分けられる。[APIの利用方法](../reference/API.md) |
| Prometheus / Blackbox Exporter / Grafana | Prometheusがメトリクスを貯め、BlackboxがHTTP・TCPを確認し、Grafanaが表示 | アプリへの追加実装が少ない疎通確認と、業務ジョブのメトリクスを併用できる。監視対象と画面をファイルで管理できる。[監視設定](../monitoring/MONITORING.md) |
| Streamlit / NGINX | 任意構成でGoldの表をブラウザー表示し、NGINXが閲覧画面と運用画面の認証付き窓口になる | Pythonで合成データの結果を確認でき、読取APIと認証境界を共有できる。[データ閲覧](../operations/GUI.md) |
| Kafka互換ブローカー / confluent-kafka | 任意のCDCで外部ブローカーからDBの変更イベントを受信 | 既存イベント契約を利用し、必須のComposeサービスを増やさずにファイル取込と併用できる。[入力経路](../setup/SOURCES.md) |
| LangChain Core | AIワークフローから、固定されたGoldデータセットを読取ツールとして利用 | データセット名や行数を制約し、表の版と公開世代を回答の根拠として渡せる。[LangChainのTools](https://docs.langchain.com/oss/python/langchain/tools) |
| Docker Compose / Dokploy | 同じサービス定義をCLIとDokployから配置 | セットアップ、ヘルスチェック、追加GUIを共通化し、配置先ごとのプロキシやCAを外部設定に置ける。[会社VMでの配置](../setup/COMPANY.md) |

1台のVMで業務SQLを実行する用途では、Sparkの代わりにDuckDBを使います。Icebergへの保存と表の版管理はPyIcebergが担当します。単一ホスト構成の処理上限は下記を参照してください。複数ホストでの分散実行は [構想と実装の対応](ROADMAP.md) に評価条件があります。[採用バージョンと公式リファレンス](../reference/REFERENCES.md)

## UNIXの責務分離とDDD

投入アプリは原本を作ります。入力アダプターは完了印とバイト列を照合して保管します。DuckDBはバッチごとにUTCのインメモリ接続を作り、承認されたSQLだけをArrowへ実行します。永続化の責務はLakekeeper、PostgreSQLとS3にあります。APIは固定された処理名とGoldデータセットを提供します。CLIとCIは同じAPIで確認できます。モデルは読取専用の利用者です。

| 文脈 | 言葉の意味 |
| --- | --- |
| 受け渡し | Rawは原本です。ファイルのSHA-256と相対パスで識別します。landing上でファイルを削除しても業務上のDELETEにはしません。 |
| 製造計画・実績 | 指図、実績、停止は別粒度です。Goldでは工場×UTC日へそれぞれ集計してから結合します。 |
| 受注・出荷 | 出荷を受注キーへ集約します。未出荷数、遅延出荷、充足率の意味は既存SQLに従います。 |
| 品質 | Silverの候補をキーごとに先に選び、代表エラーをQuarantineへ出します。最新候補が不正でも旧版へ戻しません。 |
| CDC | SQL Serverのストリーミング変更はsnapshot読取より後とし、commit/change LSNとserialで順序を決めます。業務DELETEは現在値を取り消し、Kafka tombstoneは別の生配送記録です。 |
| 時系列 | 設備の品質コードを残し、良品判定とは分離します。センサーの1分窓はUTC基準で、GOODだけを統計に使います。 |

`medallion/sources.json` と既存SQLを正本とし、列と集計仕様を固定するSHA-256は [契約マニフェスト](../../contracts/native/contract-lock.json) に記録します。 `python3 native/check_contracts.py` で一致を確認できます。業務上の「訂正」「取消」「生産日」「品質」を変更する場合は、業務オーナーと意味を決めてからSQL・独立期待値を更新します。標準構成ではDuckDBとPyIcebergを使い、設備ファイルはIcebergバッチで集計します。追加構成のSail、RisingWave、GreptimeDB、InfluxDB、DataFusion、Ballista、Cometは、[比較試験](../testing/EVALUATION.md) と [運用ツール](../operations/TOOLS.md) に起動方法と検証条件があります。

### データ製品の契約

[データ製品台帳](../../contracts/native/data-products.json) は、
各Gold表の用途、行を特定するキー、日付の意味、入力、確認先の役割を
定義します。日次生産は生産管理、出荷の充足状況は出荷業務、
設備の最新値・1分集計は設備保全が意味を確認します。
利用者は [読取API](../reference/API.md) や閲覧画面で同じ定義を確認できます。

会社で採用するときは、台帳の役割を実際の担当チームへ割り当てます。
解釈変更のレビューでは、台帳のキー、仕様上の対象表、業務SQL、
独立した期待値、影響を受ける画面を一緒に照合します。
ファイル・CDC・SQL経路は同じ業務キーに従い、別の公開名前空間で管理します。

## 公開と失敗時の一貫性

Icebergは表ごとにコミットします。同期の `medallion` ジョブが、
業務、設備の順に処理し、それぞれの完了済みスナップショットを
`gold._release` に登録します。業務側が失敗した場合は公開を進めません。
設備側が失敗した場合は、正常に完了した業務と最後に確定した設備を公開し、
設備の確定日時と更新保留を示します。設備が一度も確定していなければ、
その世代の設備表は未公開です。

途中で失敗するとIcebergの各表を直接読む利用者には `main` の途中結果が
見える場合があります。複数表を同じ条件で読むときは公開世代を固定します。
公開世代を参照可能にしている間は、そこから参照する表スナップショットも
失効させないよう保全します。[公開世代と設備の状態](../reference/API.md)

1つのCompose projectで各namespaceのwriterは1つです。複数レプリカや他製品からの並行書き込みは運用範囲外です。CPU、メモリ、原本サイズ、テーブル走査の行数とサイズには上限を設けています。単体100,000行・業務表64 MiBの走査上限を超えた場合は、別のdataset分割や分散構成を検証してから適用します。

### ファイル受け渡しから公開まで

```mermaid
sequenceDiagram
  participant F as データ投入アプリ
  participant W as Lakehouse ワーカー
  participant S as SeaweedFS S3
  participant I as Iceberg表・Lakekeeper
  participant D as DuckDB
  participant R as 読取API・画面
  F->>W: 原本とSHA-256完了印を受け渡す
  W->>S: 照合した原本を保存する
  W->>I: Bronzeとファイル台帳を確定する
  I-->>W: 固定したBronzeのスナップショットを返す
  W->>D: Arrowを登録して業務SQLを実行する
  D-->>W: Silver・Quarantine・Goldを返す
  W->>I: 派生表のスナップショットを確定する
  alt 全ての表を保存できた
    W->>I: gold._releaseに公開世代を記録する
    R->>I: 公開世代が指す表の版を読む
  else 保存中に失敗した
    R->>I: 前回の公開世代を読む
  end
```

## 作業に合わせて構成を選ぶ

| Compose | 追加される機能 | 使用する場面 |
| --- | --- | --- |
| `compose.yaml` | ファイル取込、SQL集計、Iceberg、Gold API、Grafana | [本運用](../setup/START.md) |
| `poc/compose.yaml`、`poc/compose.diagnostics.yaml` | 合成照合イメージと診断画面 | [隔離PoC](../../poc/README.md) |
| `deploy/operations/compose.gui.yaml` | Goldと公開世代の閲覧 | 運用者がブラウザーで集計を照合 |
| `deploy/monitoring/compose.host-metrics.yaml` | Prometheusが社内Linux VMのCPU、メモリ、ディスク、ネットワーク、到達性をmTLSで収集 | GrafanaとOpenObserveに表示する [社内VM監視](../monitoring/OBSERVABILITY.md) |
| `deploy/operations/compose.tools.yaml` | OpenObserve、InfluxDB 3 Core、Explorer、運用ポータル | 監視の調査、時系列SQL |
| `deploy/monitoring/compose.alerting.yaml` | Alertmanagerによるオンプレ通知 | 発報・復旧を承認済みの通知先へ送る |
| `deploy/sources/compose.cdc.yaml` | 外部Kafkaからの変更取込 | 到着順と更新順、再開位置を管理 |
| `compose.cdc.infrastructure.yaml` | Kafka・Connectを分離配置し、SQL Server CDCの発行元を用意 | JVMを使う任意の隔離PoC。[CDC基盤](../reviews/cdc-infrastructure.md) |
| `poc/compose.cdc.ui.yaml` | 専用Kafkaの認証付き管理画面 | JVMを使う別Composeの短期PoC。[Kafbat UI](../testing/CDC-UI.md) |
| `tests/compose/compose.duckdb-ui.yaml` | DuckDB 2.0.1公式UIを合成DBで試す | ループバックの隔離PoC。[DuckDB公式UI](../testing/DUCKDB-OFFICIAL-UI.md) |
| `deploy/network/compose.cloudflare.yaml` | Cloudflare Tunnel・Accessの承認を通るGold参照 | 拠点外へ許可した世代と列だけを提供する |
| `tests/compose/compose.evaluation.yaml` と設備・S3の追加ファイル | Sail、DataFusion系、RisingWave、GreptimeDB、RustFSの隔離試験 | 企業の要件や別エンジンを合成入力で照合する |

[追加ツールの役割と使い方](../operations/TOOLS.md) · [構想上の候補と評価項目](ROADMAP.md)

## 実装の責務と入口

| 責務 | 変更箇所 |
| --- | --- |
| 定型HTTP、トークン、ジョブ実行 | [native/api.py](../../native/api.py) |
| 原本、完了印、Bronze | [native/landing.py](../../native/landing.py) |
| S3、カタログ、契約表 | [native/storage.py](../../native/storage.py) |
| DuckDB、設備の集計、Gold公開世代 | [native/engine.py](../../native/engine.py) · [native/sensor.py](../../native/sensor.py) |
| 合成入力と独立期待値の照合 | [poc/verification.py](../../poc/verification.py) |
| 外部Kafkaとの接続と再開位置 | [native/cdc.py](../../native/cdc.py) · [CDC状態の実装](../../infra/cdc/state.py) |
