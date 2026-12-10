# Foundation R CDC Infrastructure

<!-- doc-purpose:start -->
> **役割:** Kafka、Connect、実行イメージの検証と復旧の境界を整理する。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当
>
> **読むタイミング:** CDC基盤の隔離環境と配布物をレビューするとき。
>
> **前提となる資料:** [Foundation R内包CDCの現状と設計差分](<cdc-self-contained-design.md>)
>
> **次に読む資料:** [内包CDCの受入と配布物の復旧](<cdc-self-contained-acceptance.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

Apache Kafka 4.3.2のJVM版（KRaft）を専用ブローカーに使い、SQL Serverの変更を
Debeziumで取り込みます。Connectは公式Quayの `quay.io/debezium/connect:3.6.4.Final` を
明示タグで起動します。派生ビルドは行いません。既定のCore、既設CDC、
従来のRedpanda受入、実データの取り込み先は変更しません。

対象表と環境ごとのKafka名前空間は
[CDC対象テーブルの設定と初期化](../setup/CDC-CONFIGURATION.md) を参照してください。

## 起動前の確認

* DBAが承認したSQL Server接続権限と対象表を、同じDBで読み取り照合します。
  DBAが承認しないSQL作成、捕捉再作成、GRANTは行いません。別環境のSQL登録設定、
  topic、offset、schema history、volumeは流用しません。
* Kafkaブローカーとビルダーは公式配布物の固定参照を使い、
  Kafkaの実行JVMでは承認済みJava 21更新レベルを確認します。
  KafkaのTrivy、OCIアーカイブ、起動先の既存の検査は維持します。
* Connectの実行情報は診断に記録します。設定したイメージタグ、RepoDigest、
  イメージID、アーキテクチャ、取得できたDebezium・Kafka Connect・Javaの各版、
  Git SHA、GitHub run IDを区別します。RepoDigestと内部の版は固定値との照合や
  合否判定に使いません。取得できない項目は実測値と区別します。

## 分離と容量

配備する場合は専用の共通Composeと証明書照合用の追加Composeを、Coreとは異なる
新規既定の `foundation-r-cdc` プロジェクト／専用Appで評価します。
`cdc-infrastructure` プロファイルを意図して選んだ場合のみ対象となります。
既設のComposeファイルとは重ねず、通常のCore Appには追加しません。
管理APIやKafkaポートをホスト、プロキシ、Public DNSに公開しません。
broker内部ネットワークとConnectのSQL用経路を分離し、SQL宛通信の許可は
運用側で接続先一つに制限する前提です。Dockerのブリッジだけでは
宛先制限を証明できません。Coreのbroker接続、信頼境界、外向き経路を伴う
実サイト組み込みは別の設計・承認です。

初期の単一broker／単一workerは障害切替や本番容量を保証しません。
レプリケーション係数は評価用に1、全topicを評価用に1 partitionとします。
CDCデータは72時間保持の `delete`、config・offset・statusは `compact` のみ、
configは必ず1 partition。schema historyも1 partitionで `delete` のみ、
時間もbytesも無期限です。保持契約のbytes無制限はディスク無制限を意味
しません。最大流入量・1レコード最大サイズ、segment/compaction用余裕、
72時間データと履歴の増分、volumeのクォータ、停止基準を実測して承認します。
平常時のRAM、CPU、ディスク増加、lag、再起動後の追い付き時間を別に記録し、
証拠が揃うまで運用容量として案内しません。

## 名称移行とロールバック

新規環境は設定例の `foundation-r-cdc` と `cdc-broker` を使います。実際の
Composeプロジェクト、専用ネットワークとボリューム、Kafka内部topic、データtopic
接頭辞、Connect groupとConnector名は環境別の名前空間JSONで指定します。

既存環境は現行の設定と識別子を記録し、[既存の名前空間例](../../infra/cdc-infrastructure/config/examples/cdc-namespace-existing.json)
を基に、同じ project、resource prefix、broker alias、Connector、group、topicを
明示します。既存の鍵参照を保持する場合は `legacy_secret_paths: true`（省略時も互換）を
指定します。保存された参照先を置換すると既存設定との不一致で止まります。
同じ状態を引き継ぐ検証では、事前にtopic ID・offset・commit LSN・schema historyを
記録してから、brokerだけを起動し `check-broker`、Connect起動後に `check` を実行します。
既存環境に `bootstrap` は使いません。復旧点が照合できなければ新規topicを
作らず停止します。同じボリュームを使う新旧プロジェクトを同時起動しません。

ロールバックでは候補のコンテナを停止し、元の構成・イメージを保存した隔離環境で戻します。
共有volume・networkは削除せず、`down -v` は使いません。実サイトでの接続、変更、
デプロイはこの手順の受入対象ではありません。

設定ファイルの `CDC_STAGE3_*` は今回の移行リリースに限りPython検証CLIから
読み取れます。`CDC_INFRA_*` と同じ項目を両方設定して値が違えば停止します。
Composeを直接実行するファイルでは新しい `CDC_INFRA_*` のみを使用してください。
次リリースで旧接頭辞の受付を終了します。

## Kafkaの配布物の証跡と復旧

Kafkaの「タグの到達先」「OCI index」「linux/amd64 manifest」「config」と、
OCI tarのSHA-256を区別します。tarに含まれるlayerとconfigも照合し、
使い捨て環境で読み込んだlinux/amd64 manifestと実行JVMを確認します。
Dockerのcontainerdが返す対象platformのIdはmanifest digestであり、
config digestではありません。

承認済みのKafkaイメージは、作成方法、入力参照、manifest、config、
アーカイブSHA-256とともに、承認済み管理registryの不変参照、または
VMとは異なる保管先の検証済みOCIアーカイブとして保持します。CIが行うのは
検証と一時アーカイブ作成までで、管理registryへの登録・実サイトへの復旧は
しません。Connectの起動にはここでいうKafka用のOCIレシートは使用せず、
設定済みの公式タグ `quay.io/debezium/connect:3.6.4.Final` で起動します。

開始前と再起動前に、対象cluster ID、固定topic識別、設定、既知のoffset／
履歴を照合します。offsetとschema historyは**イメージのアーカイブとは
別の状態**です。実サイトの復旧手順では、停止時点の専用broker状態と
保護された登録設定、台帳を一組として保存します。不一致、欠落、読取不能、
旧stateとの混在時は停止します。別の新規topicへ同じ名前を流用したり、
既設stateを移動、リセット、削除したりしません。実運用で新旧ランタイムを
切り替える操作やバックアップからの状態復元は、本合成受入とは別承認です。

## 検証入口

[scripts/cdc_infrastructure.py](../../scripts/cdc_infrastructure.py)
は汎用CDCのテーブル設定（schema_version: 1）、独立した名前空間、接続実体の照合を行います。
DBAによる事前設定と、名前空間の検証を済ませてください。
対応設定と失敗条件は [CDC設定](../setup/CDC-CONFIGURATION.md) を参照してください。
事前検証済みのKafka配布物は `foundation-r-cdc-kafka:oci-<config>` の
形式で照合します。Connectは `quay.io/debezium/connect:3.6.4.Final` を使用します。

## 単一VM・閉域LANの短期ローカルPoC

この方式は、運用者が隔離を確認した閉域LANの単一VM・短期PoC専用です。
Kafkaにローカル方式を選ぶときは、対象checkoutから作った
`foundation-r-cdc-infra-kafka:main-<HEADの先頭12桁>` と、その作業元を
照合します。KafkaにdigestまたはOCIレシートを指定した場合は承認済みの
配布経路を使い、照合に失敗してもローカル方式へ切り替えません。

`--env-file "$site" --namespace-config "$namespace" --table-config "$tables" --local-poc plan`
の後、新しい専用資源に限り、私有の `--state-receipt` を指定して
`bootstrap` を実行します。CLIはbroker起動、全topic事前作成・検査、
Connect起動、ConnectorとtaskのRUNNING確認の順に進めます。また、CDCの
継続証跡はイメージの記録とは別です。確定位置がまだ読めない場合は停止し、
合成データの到達確認後に再初期化せず `capture-state` で保存します。
既存環境は `bootstrap` を使わず、名称移行と復旧の手順に従います。

## 合成受入の合否

同一リポジトリの隔離CIで、明示した合成表を対象に初回snapshotと変更を確認します。
Kafka配布物の照合、秘密入力、TLSとネットワーク境界の確認は、
Iceberg・Trinoまでの汎用CDC受入とは分けます。
変更の評価で本番に接続したり、DBAの操作を代行したりしません。

## SQL ServerのTLSモード

TLS暗号化（`driver.encrypt=true`）は両モードで有効です。既定は
`CDC_INFRA_SQL_TRUST_SERVER_CERTIFICATE=false`（省略可能）です。本番は
既定を使い、`SQL_CERT_HOST` にサーバー証明書のDNS名、
`TRUSTSTORE_FILE` にCA証明書を含む正規のPKCS#12を設定します。
SQL propertiesとtruststoreはいずれも、実体ファイルの絶対パス、Connect実行UID
1001所有・0600が必要です。リンクは使えません。ホストのCLI利用者に読取権限を
広げないでください。`plan` と `topics --initialize` は実体・所有者・モードだけを
確認します。Kafkaのtopic契約確認は従来どおりです。

非公開propertiesの `user`、`password`、`truststorePassword` はそれぞれ1行です。
`register --initialize` は、マウント・実行UIDを照合した専用Connect
の中でだけキーを確認します。truststoreパスワードは空白やバックスラッシュのない
印字可能ASCIIを使用します。verified TLSではDER形式のPKCS#12（最大4 MiB）にMACがあること、
同じJREでそのMACとパスワードを検証でき、X.509証明書を含むことを登録前に確認します。
秘密の値は検査プロセス内から出さず、本番の取得もConnectのFileConfigProviderが
読み取り専用のbindから行います。失敗時は固定ラベルだけが返ります。

Debeziumのタスク開始ログ向けに、上流が秘匿する全設定キーと
大文字・小文字を区別しない条件を、固定の `custom.sanitize.pattern` に明示します。
既存コネクターの設定にこの項目がなければ再登録は差分として拒否し、CLIは自動で
置換・再起動しません。運用者が管理手順に従い、再起動前に設定の追加と既存ログの
取扱いを確認してください。既存ログへの露出が疑われる場合はアクセスを制限し、
組織の手順に沿って記録の範囲と該当パスワードの更新要否を確認してください。
Composeの直接操作では、共通の `compose.cdc.infrastructure.yaml` に
`compose.cdc.infrastructure.verified-tls.yaml` を追加します。
CLIはモードに応じて自動選択します。

自己署名証明書を使う隔離・非本番PoCだけ、明示的に
`CDC_INFRA_SQL_TRUST_SERVER_CERTIFICATE=true` とできます。通信内容は
暗号化されますが、接続先の身元を検証せず、なりすましを検出できません。
このモードでは `SQL_CERT_HOST` と `TRUSTSTORE_FILE` の行を削除し、
propertiesは `user` と `password` のみを設定します。Truststoreは不要で、
共通Composeだけを使います。モード切り替えで登録済みConnectorを自動上書き
しません。登録済み設定との差分は従来どおり拒否します。
