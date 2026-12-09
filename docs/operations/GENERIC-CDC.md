# 汎用CDCの構成・運用・隔離受入

<!-- doc-purpose:start -->
> **役割:** 汎用CDCのデータ経路、導入・保全・診断の境界と隔離Hostedの実測結果を確認する。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当 / 評価・報告担当
>
> **読むタイミング:** 汎用CDCの導入・障害対応を計画するとき、または合成受入と本運用の差をレビューするとき。
>
> **前提となる資料:** [CDC対象テーブルの設定と初期化](<../setup/CDC-CONFIGURATION.md>)
>
> **次に読む資料:** [CDC Control DBの限定運用](<../../infra/cdc_control/README.md>) / [標準CDCのRawから隔離復元する](<../testing/CDC-SHADOW.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## この構成で何が変わるか

対象を設定で選び、SQL Serverの変更をIcebergへ取り込む独立した経路です。
固定の6業務表、CDC専用SQLite台帳、旧Shadow Consumer、旧CDCデモとその検査は
現行の汎用CDCを動かすために使いません。旧名前空間や保全済みデータを
この変更で削除・移行するわけではありません。廃止対象はCDC専用経路だけです。
ほかのデータ投入アプリ・Edge・BI・公開済みGoldの利用権限や、
通常のShell／OCI／セキュリティ検査を変更する理由にはなりません。

```text
DBAが承認・設定したSQL Serverの表
    ↓ Debezium（初回行と変更を配信）
    ↓ Foundation R専用Kafka topic（配送位置を持つ）
native-cdc（明示許可した表を購読、Kafkaの自動commitなし）
    ├─ Raw: キーと値の配送原本
    ├─ Bronze: 表・操作・主キー・変更前後・LSN／配送座標
    ├─ Quarantine: 正規化できない原本と固定理由
    └─ 専用PostgreSQL制御DB: 位置、世代、バッチと停止理由
           ↑ pgAdminの専用reader（任意、停止してもCDCは独立）
Iceberg（Lakekeeperカタログ＋SeaweedFSオブジェクト）
    ↓ Trinoの合成参照実装：Silver履歴／最新状態をSELECT
```

Raw・Bronze・Quarantineはそれぞれ
`<namespace>_raw_cdc.delivery_history`、
`<namespace>_bronze_cdc.change_events`、
`<namespace>_quarantine_cdc.invalid_events` です。
PostgreSQLはデータ本体の保存先ではありません。Kafkaの位置と原本、
IcebergのテーブルUUIDとスナップショット、制御DBのcheckpoint
（保存済みの最終配送位置）を相互に確認します。同じ配送はクラスタ、
Topic ID、partition、offsetで特定します。テーブル名やoffsetが同じでも、
作り直したtopicを同じ配送履歴とは扱いません。

### 履歴と最新状態の違い

| 見たいもの | 使う層／判定 |
| --- | --- |
| 届いた内容をそのまま確認 | Raw。Kafkaのキー・値、null値の配送、座標を保持。機微な原本のため閲覧は限定します。 |
| 何が変わったか、前後を読む | Bronze。操作 `r/c/u/d/tombstone` と前後の値、元表、commit/change LSN（SQL Serverのログ位置）、イベント順序、schema版を保持します。 |
| 原本を保全し理由を調べる | Quarantine。原本と固定理由を限定利用し、内容をログやPRに載せません。安全に確定できる一般的な不正配送と、位置を進めない世代・整合性違反は区別します。 |
| 列を業務型で読む | TrinoのSilver Typed History参照例。許可した列の型を明示し、固定の業務列をConsumerへ追加しません。 |
| 現時点で存在する行を読む | 主キーあり、かつ `current_state=true` の表だけ。複合キーの列順を保ち、正規化したLSN・serial・配送座標で最新行を決めます。業務削除は `d` のみ。Kafkaの値なし通知（tombstone）だけで行を消しません。 |

同じ正規化主キーが複数のクラスタ・Topic ID・partitionにまたがる場合、
最新状態ビューは該当キーを返しません。ビュー作成後に競合が発生しても
同じ判定です。診断では競合を集計してルーティングを調べ、任意の一方を
採用しません。主キーなしの表は履歴のみです。Trinoは合成受入で検証する
参照クエリエンジンで、標準構成に追加の常駐ストリームエンジンを入れません。
型付け例は対象JSONスカラーに限り、任意のSQL Server論理型・高精度Decimal・
タイムゾーンがそのまま変換できるという証明ではありません。

## 運用担当者の順序

1. **DBAと確認。** 対象DB、スキーマ、表、主キー、既存capture instanceで
   取得される列、利用者の権限と最小保持期間を確認します。SQL ServerのCDC
   有効化、テーブルの追加許可、capture instanceの切替はDBAの操作です。
   Consumer／Connectorが実DBのDDLや権限を自動発行する前提ではありません。
2. **環境を分離。** [設定と初期化](<../setup/CDC-CONFIGURATION.md>)で
   v2 JSON、専用topic prefix／group／Iceberg名前空間、および非公開設定の
   読取専用マウントを突合します。既存groupやtopicを再使用しないでください。
   Kafka TLS・信頼CA・書込権限を承認済みの経路で確認します。Kafkaの
   一時的なPLAINTEXTはHosted合成網だけの条件です。
3. **制御DBを準備。** [限定運用ガイド](<../../infra/cdc_control/README.md>)に
   沿って既存PostgreSQL内に専用DBを作り、migration、app、readerを分けます。
   appは制御用DML、readerは読取り、migratorは明示作業に限定します。
   通常ロールを開く前に、専用DBへの許可と他DBへの拒否を実HBAで確認します。
   LakekeeperのDB・既存認証規則・ネットワークを流用して権限を広げません。
4. **起動して観測。** 明示したbrokerと必要なtopic、Connectの状態、
   SQL Serverの初回読み取り、RawとBronzeの保存、同期commitの順に確かめます。
   不一致や保留があれば、通常運用として最初から始め直さないでください。
   ログには固定理由だけを残し、原本・設定・認証値は別の限定経路で保全します。
5. **診断UIは任意。** pgAdminは診断用内部網・専用volumeとreaderのみで使い、
   他のDB／Lakekeeperや、app・migrator・管理者ロールには接続させません。
   Dockerのホストportは公開せず、Linuxホスト上の
   `scripts/cdc_pgadmin_loopback.py` が承認済みのleafと宛先を検証し、
   IPv4 localhostに期間限定でTLSをそのまま中継します。ブラウザー側でも
   対象の証明書を信頼・照合し、検査の無効化で回避しません。
   LAN・インターネットに公開する手順ではありません。

### 追加表・列変更

対象表の追加はDBAの承認とv2許可リストの更新を経て、他の表のTopic IDや
位置を変更せずに扱います。既存のSQL Server表へnullable列を追加しても、
既存capture instanceの取得列は自動で増えません。物理表のDDLとKafkaに
届くschemaを別々に確認してください。取得列を変える計画では、DBAによる
capture instanceの管理、対象期間・LSNと欠損の確認、ConnectorとConsumerの
capture世代のレビューが必要です。既存captureと自動で連続するとみなしません。
合意済みマーカーの欠落・不一致はRawと隔離に証跡を残し、確定位置を進めません。

### 曖昧な障害でやらないこと

通常は「Raw → Bronze（必要なら隔離も）→ PostgreSQL checkpoint → Kafkaの
同期commit」の順です。この4つは単一トランザクションではありません。
再起動時に確定済みの証跡を照合し、未確認の保存やcommitを成功とみなしません。
無理に処理を再開するのではなく、次の止まり方を記録します。

| 兆候 | 確認先と判断 |
| --- | --- |
| Catalog・ストレージ障害 | 対象table UUIDと直前snapshot、対象eventのRaw/Bronze件数、DBとKafkaの位置を比較。復帰後も証跡が揃わなければ手動判断。 |
| Kafkaの位置がずれた | `KAFKA_CHECKPOINT_DIVERGED`。groupのcommit、同じTopic IDの範囲、制御DBを比較。group offsetのresetを復旧の既定手順にしない。 |
| 保持期限で必要範囲を失った | `KAFKA_RETENTION_GAP_OR_RESET`。low/highと必要位置、保全したRawの有無を確認。最古や最新へ自動で進めない。 |
| 世代マーカーが違う | DBAが確認した実capture世代と、Connectorが配信するマーカーを別々に確認。旧位置を推定して続行しない。 |
| 隔離イベント | 理由コードで一般不正とブロックを分ける。個別データの調査は公開ログ・ブラウザーの証跡の外で行う。 |

### バックアップ、復元、Raw再処理は別操作

- **論理バックアップ**は専用PostgreSQLの制御メタデータだけです。固定表を
  単一スナップショットで読み、binary COPYのアーカイブと独立保管する
  レシートを作ります。Iceberg、Kafka、Lakekeeperやホスト全体の保全とは別です。
- **復元**は同じクラスタの別の空の専用復旧DBにだけ実施し、元DBを上書きしません。
  元アーカイブの独立したハッシュ、本人が承認した対象の証跡、単一接続と
  ロール状態を照合してから行います。復元後に最長15分だけreaderの新規接続を開き、
  `python -m native.cdc reconcile-restored` で全設定対象の実Kafka位置、
  Iceberg証跡と復元済みDBを読み合わせます。appとmigratorはNOLOGIN。
  合っていても本番Consumerへの切替・自動昇格ではありません。
  不一致を見つけてもKafkaへのcommit、Iceberg appendやDB更新を行いません。
- **Raw再処理**は[隔離再処理ガイド](<../testing/CDC-SHADOW.md>)に従い、
  topic ID・partition・範囲・checkpoint世代・固定Rawスナップショットを
  立証してから別のIceberg名前空間に派生結果を作ります。最大1,000配送、
  liveへの適用・Kafka位置の変更はしません。承認と照合なしに元へ戻しません。

## PoCのマージ判定

マージ前に合格を求めるのは、GitHub-hostedの隔離環境で合成データによる
汎用CDCの基本経路が成立することです。本番利用や会社VMでの受入の承認では
ありません。最終候補と同じ変更に対して、次の3段階を確認します。

| 段階 | マージに必要な証跡 |
| --- | --- |
| `source-quality` | 公開ソース検査、Gitleaks、Ruff、pycodestyle（79文字）、compileall、単体試験の成功。変更の独立レビューでBLOCKER・MAJORとも0件。 |
| `security-minimum` | 今回の必須経路で実際に使ったOCIイメージを記録し、公式配布元、使用した版と内容の識別子、未承認のCRITICAL 0件を確認。実検出数と承認例外数は別記し、検査できなかったものを0件に数えない。 |
| `cdc-e2e` | PostgreSQL制御DBの静的検査・初期化、Consumerによる実接続・checkpoint記録を確認。合成SQL ServerからKafka、Raw／Bronze Iceberg、Trino Current Stateまで実際に通し、以下の振る舞いと後片付けを確認。 |

公式の安定版に固定できるイメージは、省略しない版とdigestで固定します。digestを
固定できない事情があり、公式の完全版タグを使うときだけ、製品、完全版タグ、配布元、
理由、確認日、実際のイメージID、スキャン結果、更新時に再照合する手順を記録します。
タグだけで別の実体を同じものとみなしません。既存のOCI成果物の識別・照合の契約と
Fedora RPMの署名検証は維持し、すべてのOCIに配布元の署名を新たに要求するわけでは
ありません。使っていないイメージの再承認や全イメージの一括再スキャンは別作業です。

初回snapshotから、INSERT・UPDATE・DELETEとtombstoneのそれぞれを追跡し、保存された
event IDの重複がないことを確認します。Consumer再起動後の継続、Iceberg保存失敗時に
Kafka offsetを先に進めないことも、書込み失敗を模した検査で確認します。ログ、成果物、生成文書に秘密値が出力されていないことと、試験資源の
後片付けを確認します。必須検査の失敗、未実行、結果不明は合格に数えません。

### 追加試験と会社VMへ残す範囲

pgAdminは任意起動の診断UIです。TLS入口・実readerのSELECTや変更拒否を含む
pgAdminの自動試験と、PostgreSQLの詳細な権限・DB境界、バックアップ／復元の試験は、
このHostedのマージ条件に含めません。別に自動試験を実行した場合は成功、失敗、
未実行を区別し、画面状態だけで必須CDC結果を書き換えません。会社VMでは次節の
操作と権限を、合成データで改めて確認します。

標準Hostedで実サービスに注入するコミット境界の故障は1つです。Rawが1件
保存され、Bronzeを書き込む直前で止め、Kafkaと制御DBの確定位置が進まないことを
確認します。その後の再起動でRawが重複せず、Bronzeが1件保存されることと、両層の
Icebergの世代を検証します。Raw書込み直前、Kafka commit直前、およびKafkaが
commitを受理した直後の残り3つは明示診断です。標準実行では未実施と表示し、
各境界を網羅する単体検査は残します。以前の同一Hostedランナーの観測では4境界が
約7分15秒、Bronze区間は約1分50秒でした。実測前の短縮見込みは約5分20秒です。

Catalog・SeaweedFS・PostgreSQLを意図的に停止させる障害マトリクスと、Kafka
groupのoffsetを強制変更する試験は明示診断に残し、標準Hostedでは未実施と表示します。
通常のConsumer再起動、保存前のoffset確定防止、保持切れ検知の検査とは別です。
[PR #90の合成試験](https://github.com/hiromura16/lakehouse-foundation-R/actions/runs/48311834585/job/148331641570)では
groupが空であることの確認段階で停止し、resetコマンドは実行されませんでした。
確認できなかった理由はログから判別できず、強制resetやその後の検知が直ったとは
扱いません。

## 過去に実行した合成受入

[GitHub Actions 合成E2E](https://github.com/hiromura16/lakehouse-foundation-R/actions/runs/48136224267/job/147725322508) と
[ソース検査](https://github.com/hiromura16/lakehouse-foundation-R/actions/runs/48136224221) が成功しました。
対象のPR headは `45ca7d0d2f6fb7f615d8e12fdf7d521af6d27e5e`。
PRのcheckoutはGitHubの合成マージrefであり、headと同一とは限りません。
この文書を追加したコミット、別のブランチ、別環境の実行結果には読み替えません。

| 確認区分 | 合成Hostedで確認した内容 |
| --- | --- |
| 通常・追加 | 新規合成表の単一／複合／主キーなし、初回snapshot、追加・更新・業務削除・tombstone。追加表と空白／Unicode名。検証用Trinoから履歴・最新状態、分岐キーの除外を照合。 |
| スキーマ | 実SQLのnullable列追加と「旧captureには増えない」を確認。別途schema付き合成Kafka配送で互換nullable、Poison原本の隔離、世代マーカー欠落／不一致での停止を確認。 |
| 障害と復帰 | Raw/Bronzeの書込み前、Kafka同期commitの直前・応答喪失を模した受理直後で停止と再開。実Catalog／SeaweedFS／PostgreSQLの各停止・復帰を別々に試し、対象配送の件数、位置、table UUID／snapshotが期待どおりで重複しないことを確認。 |
| Raw・境界・他経路 | Kafka配送とのRawバイト一致、固定範囲の隔離再構築、合成groupだけのoffset resetと保持切れ、期待した停止理由・永続化されたブロック。Edge Outbox保留／再送の両方で別のCDCが進行。 |
| 復元 | 専用DBの論理バックアップと空DBへの復元。同じ実行状態では読取り照合が成功、元を1件進めた古い復元では拒否。両方の観測でKafka・Icebergと制御台帳（checkpoint世代含む）を非変更。さらに合成専用の一時引渡しで実Consumerが停止し、古い位置を適用しない。 |
| pgAdmin | 診断網のロール許可とLakekeeper拒否、内部TLSとlocalhost中継。Chromiumが同じSANの別証明書を拒否し、固定leafでだけログイン。実readerでSELECT成功、DDL/DML拒否、停止後のCDC進行。 |

安全な再現先は同一リポジトリのGitHub-hosted Linux amd64の使い捨てrunnerです。
当時のworkflowはrunnerの実行IDと試行ごとに資源を分離し、作成した合成資源だけを
終了時に削除します。KafkaとConnectは同じジョブで構築してTrivy／Fedora検査を
通過したOCIのmanifestとconfigに一致するものを使用します。既存の暗号化OCI
受け渡し検査や通常のTLS／全体パイプライン受入は別の検査で、置き換えません。
`GENERIC_CDC_SQL_TO_TRINO_PHASES_PASS` と、先行する各固定結果を確認し、
途中までの成功、ログ欠落、失敗、未実行を全体合格とみなしません。

## 会社VMで行うPoC受入（未実施）

マージ後、会社VMの別途承認された隔離先に新しいnamespaceを作ります。既存の
正式環境を上書きせず、実データは使いません。次を合成データで確認します。

1. 合成SQL Server表で初回snapshotからINSERT・UPDATE・DELETEまでを追い、
   Raw／Bronze Iceberg、Trino Current State、PostgreSQL checkpointとKafka offsetを
   突き合わせます。Consumerの再起動後の継続とストレージ障害後の復帰を確認します。
2. PostgreSQLへ各ロールで直接接続します。appは制御用のDMLが可能、readerはSELECTが
   可能でINSERT・UPDATE・DELETE・DDLとLakekeeper DBへの接続が拒否されることを
   確かめます。migratorは初期化・移行専用で、通常稼働に使われないことを確認します。
3. pgAdminのTLS入口から意図したserver・database・usernameを照合し、readerの
   SELECTと画面からの変更拒否を手動確認します。TrinoはobserverモードでSQLを実行し、
   BronzeとSilverの履歴と参照結果を確認します。
4. PostgreSQLの接続・権限・checkpointを手動診断し、隔離した復旧先でのバックアップと
   復元は元DBを上書きせず運用手順と照合します。

## 完了報告と未確認事項

Hostedの基本PoCでは、実際に使用するイメージのOSパッケージ一覧を原則必須とし、
検出した言語パッケージの重大検出もすべて判定する。言語パッケージの認識状況は
役割ごとに `OBSERVED`（予定した種類を認識）、`NOT_OBSERVED`（未確認）、
`NOT_APPLICABLE`（個別の言語種別の期待なし）と区別する。たとえば公式
Lakekeeper v0.15.1のRust依存関係をイメージから検出できない場合は「Rust未確認」
であり、脆弱性がないという意味ではない。診断モードの網羅性要件は変更しない。

同一リポジトリからmainへ向けた **PR #90の隔離合成PoC** に限り、固定の
Trino 484 linux/amd64でTrivyがOSを認識できなかった場合は
`NOT_ASSESSED`（OS未評価）と明記する。照合済みの同一マニフェスト／configを
使い、Java・Go双方の依存パッケージ一覧と実際の脆弱性検査は必須。これはOSに
脆弱性がないという意味ではなく、検出された重大脆弱性を許す措置でもない。
他のPR、main、診断モード、会社VM・本番には適用しない。

例外は **PR #90 の GitHub Hosted 上の隔離された合成データ PoC** に限る。
固定された公式 PostgreSQL 18.7 / Alpine 3.24 の amd64 イメージで、
`usr/local/bin/gosu` の Go 標準ライブラリ `v1.24.6` から検出された
`CVE-2025-68121` の重大検出が正確に1件の場合だけ、承認例外として
扱う。実検出1件を0件とは表示しない。例外の期限は **2026-12-30
15:02 JST**。CISAの公式KEVに掲載された場合や、一覧を確認できない
場合は停止する。固定イメージの変更時に例外は引き継がない。
mainへのpush、他のPR、診断モード、社内・本番環境および他の検査は対象外。

PR #90の基本Hosted PoCでは、起動前に実使用イメージの検査とComposeの
イメージ名・タグ／参照の照合を行い、再取得・再ビルドを禁止する。起動後は
対象コンテナのComposeプロジェクト・サービスだけを照合し、イメージ参照や
バイト同一性の再検査は実施しない。この扱いは同一リポジトリからmainに向けた
PR #90に限る。

完了報告では最終SHA、Hosted必須3段階の結果、実際に使ったOCIの識別子とCRITICAL
0件を確認した対象、実CDCとPostgreSQLの基本結果、会社VMへ移した項目、追加試験の
成否と残る未確認事項を分けます。以前の合成合格を最終候補や会社VMでの合格として
転用しません。会社VM未実施や追加検査の結果不明も、そのまま報告します。

通信制御・証明書の社内運用、DBAによる実capture instanceの切替、実データの全型、
大容量・長期耐久、復旧時間（RTO）と許容損失（RPO）はこのPoCのマージ条件では
ありません。本番承認、デプロイ、実データ受入、未使用イメージの再承認、
本運用のoffset変更・旧資源の削除や復元は別の判断です。
