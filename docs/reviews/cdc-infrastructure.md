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

この構成はApache Kafka 4.3.2のJVM版 (KRaft) とDebezium SQL Server
3.6.4.FinalのKafka Connect workerを評価するものです。既定のCore、既設CDC、
従来のRedpanda受入、実データの取り込み先、配備設定は変更しません。
本手順では社内サーバー、既設のComposeプロジェクト、registry、SQL Serverへ接続しません。

対象表と環境ごとのKafka名前空間は [CDC対象テーブルの設定と初期化](../setup/CDC-CONFIGURATION.md) を参照してください。

## 起動前に止める条件

* 段階2の[専用SQL契約](cdc-self-contained-design.md)を同じDBと設置IDで読み取り
  照合する。DBAが独立に承認しない限りSQL作成、捕捉再作成、新しいGRANTは行わない。
  旧経路のSQLアカウント、topic、offset、schema history、volumeは流用しない。
* Kafka 4.3.2には標準イメージのJavaだけでは使えない既知の問題がある。
  brokerとConnectの**実際に起動した**JVMそれぞれでJava 21.0.13.1+2以上の
  承認済みJava 21を確認する。バージョン表示だけを攻撃の再現で代用しない。
* 固定したQuayのamd64 configでは、Debezium 3.6.4.Finalに含まれる
  Kafka Connectは4.3.0です（以前の3.7.1.Finalには4.3.1が含まれます）。
  ブローカーはKafka 4.3.2のままです。4.3.2との互換性、限定SQLロールでの
  初回読取り・変更取得、完成イメージのTrivyとFedora評価は、
  この組合せで隔離受入が通るまで未確認です。
* Debezium Connectは公式Quayの固定digestを取得します。Kafka、Connect、
  両JRE、BuildKitの台帳ではOCI index、linux/amd64の子manifest、configを
  固定します。タグは版の表示用であり、現在のタグの指す先で固定内容を
  置き換えません。公式配布元から取得したバイトが台帳のdigestと一致し、
  子manifest、config、実プラットフォーム、DebeziumとJavaの版が正しいことを
  別々に検査します。

2026-12-01にConnect用の公式Temurin UBI 9 Minimalの同一タグを再照合し、
index・linux/amd64 manifest・configを更新しました。上流はarm64を追加し、
amd64もレイヤーを再作成しています。旧・新のamd64 configは同じ基底UBI、
実行ユーザー設定、エントリポイント、Java更新版で、amd64用JRE配布物の
宣言SHA-256と追加RPMの宣言も一致しています。実際のRPM一覧または
組み立てたConnectの脆弱性が同一であることは、この上流メタデータだけでは
言えません。Kafka用AlpineやDebeziumの版、配布済みイメージIDは変更しません。
実行JVM、SQL Serverプラグイン、両方のSQL TLSモードと、作ったイメージIDに
紐づくOS/JAR検査・未評価範囲は隔離runnerで別に確認します。

## 実行イメージの脆弱性検査

同じ隔離受入でビルドしたKafkaとConnectを対象にします。SQLの証明書検証あり・
PoC両モードで受入を行い、検証ありのジョブではOCI tarと、Dockerの
linux/amd64 manifest・configの対応を再照合してから、同じ不変IDを
Trivy 0.76.2で検査します。脆弱性DBとJava DBの更新時刻と有効期限も確認します。
JAR一覧は両方、OS一覧はKafkaのAlpineで必須です。検出したCRITICALは修正版の
有無にかかわらず0件が条件です。HIGHは修正版あり・記載なしを集計しますが、
それだけで受入不可とはしません。

例外は、このConnectイメージのFedora 44だけです。TrivyがOSを評価できない場合は
**未評価**と記録し、同じイメージ内のFedora Project製RPMを、公式stable
updateinfoの公開済みCritical・Important修正と照合します。適用対象は両方0件が
条件です。公式Metalinkが現在版として示した `repomd.xml` のSHA-256と照合します。
標準配布先でその版を取得できない場合は、現行Metalinkに指定の代替配布先の
正確なURLが掲載されているときだけ、同じSHA-256に一致するファイルを使います。
Metalinkの過去版のハッシュや、未承認の配布先は採用しません。
`updateinfo` は圧縮前後のSHA-256・サイズ、取得時の鮮度、Fedoraの版を照合します。
Trivy DBの更新上限（脆弱性48時間、Java96時間）と配布元の次回更新期限、
Fedoraの`updateinfo` が7日以内であることも確認します。
取得不能、応答形式の破損、別イメージ、他のOSまたはJARの未評価は停止します。
非Fedora RPM、修正が未公開の問題、低い深刻度、実行時の到達性は、この補完の
範囲外です。Fedora OS全体を評価した、脆弱性がない、とは扱いません。

ConnectのFedora 44側は、Java 25、`krb5-libs`、`gpgme`、`gpgmepp`、`curl`、
`libcurl` とその依存 `libnghttp3` の公式更新を適用します。取得したRPMはSHA-256とFedoraの署名を確認し、
[版台帳](../../infra/cdc-infrastructure/fedora-rpms.lock)に列挙した
RPMだけをネットワークなしで更新します。更新後はRPM全件の一覧を照合し、
ConnectはTemurin 21で非rootとして実行します。
[Java 25](https://bodhi.fedoraproject.org/updates/FEDORA-2026-31641a5394) ·
[Kerberos](https://bodhi.fedoraproject.org/updates/FEDORA-2026-24d28067b1) ·
[GPGME](https://bodhi.fedoraproject.org/updates/FEDORA-2026-8c43d2932a) ·
[curl・libcurl](https://bodhi.fedoraproject.org/updates/FEDORA-2026-a275b9fb03) ·
[nghttp3](<https://bodhi.fedoraproject.org/updates/FEDORA-2026-c30f84386e>)

`curl` と `libcurl` の固定適用先は Fedora 44 の `8.18.0-16.fc44` です。
適用前は固定した上流の `-14.fc44` または同じ `-16.fc44` だけを
許可します。台帳と異なる版が見つかった場合は、自動更新や降格をせず停止します。

Debezium Connect 3.6.4.Finalの公式Quayのlinux/amd64 manifest
`sha256:cecf42220fa266a1e61352d64f21fb90f993982bd7245692c434cda7b8a4e35d`
と圧縮全23層のSHA-256・サイズを照合し、最後にRPM DBを含むlayer
`sha256:eb245273d3b0f57a03494bb6d3f3d6be185d2006563f59fdcab9380d240078e1`
のSQLite DBと同層のWALを隔離して確認しました。SQLite整合性検査は合格。
対象9パッケージの実測は次のとおりです（すべてx86_64）。

| パッケージ | 上流ベースで実測したEpoch:Version-Release |
| --- | --- |
| java-25-openjdk / java-25-openjdk-crypto-adapter / java-25-openjdk-headless | Epoch `1`、Versionの要素 `25 / 0 / 4 / 1 / 1`、Release `1.1.fc44` |
| krb5-libs | `0:1.22.2-4.fc44` |
| gpgme / gpgmepp | `0:2.0.1-5.fc44` |
| curl / libcurl | `0:8.18.0-14.fc44` |
| libnghttp3 | `0:1.18.0-1.fc44` |

`libcurl` の固定先 `8.18.0-16.fc44` は `libnghttp3` の1.19.0以上を
要求します。上流RPM DBのコピーに対し、他の8パッケージだけではこの依存で
停止し、同じ署名鍵で検証した `libnghttp3-1.19.0-1.fc44` のみを加えると、
インストールしないRPMのトランザクション試験が通りました。
この依存の追加はFedora安定版の機能更新で、CVE修正としては数えません。

これは上流ベースのRPM台帳を確かめた証跡で、完成イメージの検査結果では
ありません。署名検査・最終適用版・脆弱性の停止条件は変更しません。

汎用イメージ検査の判定や除外規則は変更しません。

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

## 配布物の証跡と復旧

上流の参照は「tagの到達先」「OCI index」「linux/amd64 manifest」
「そのconfig」の四つを区別し、ビルドした実行イメージも同様に識別します。
保存したOCI tarのSHA-256はこれらとは別です。tarに含まれるlayerと
configもすべて読んで照合し、最終的に使い捨て環境で読み込んだ
linux/amd64 manifestと実ユーザー・JVMを照合します。Dockerのcontainerd
では対象platformのIdはmanifest digestであり、config digestではありません。
OCI検証でmanifestからconfigとlayerのバイトを別途追跡し、起動後に
コンテナ自身が選んだplatform manifestも再照合します。metadata確認のみを
Docker実行、あるいは空の環境からの復旧の証拠と見なしません。

CIではConnectを台帳に固定したlinux/amd64 manifestで組み立てます。
ビルド前に公式配布元で固定index・子manifest・configを照合してレシートを作り、
ビルド後は同じ固定参照から再取得した結果と照合します。
アーカイブの先頭レイヤーは、固定した上流実体と順序・SHA-256が一致することを
確認します。証跡やレイヤーの不一致があればロード前に停止します。
digestによる内容の照合を、新たなOCIベンダー署名の確認とは扱いません。
Fedora RPMの署名検証は別に維持します。

承認済みの実行イメージは、入力のdigest/JVM/作成方法/出力manifest/
config/アーカイブSHA-256とともに、承認済みの管理registryの不変参照、
またはVMとは異なる保管先の検証済みOCIアーカイブとして保持します。
CIは検証・一時アーカイブ作成まで。管理registryへの登録も実サイトへの
復旧も実行しません。配布先の権限、消去保護、保管期間、所有者は別に承認します。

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
事前検証済み配布物は `foundation-r-cdc-kafka:oci-<config>` と
`foundation-r-cdc-connect:oci-<config>` の形式で照合します。

## 例外: 単一VM・閉域LANの短期ローカルPoC

この方式は、運用者が隔離を確認した**会社LAN内の単一VM・短期PoC専用**です。
本番・外部配布・CIでは禁止し、管理registry digest／OCI receiptの既存方式を使います。
digestまたはOCI receiptが指定されているときは、`--local-poc` があっても既存の承認経路を優先します。
照合に失敗してもローカル方式に切り替えず、digestとローカルタグの混在も拒否します。
ツールはLANの分離や運用目的を自動判定できません。タグのGit SHAは作成元の
署名ではないため、信頼できる作業者が対象HEADからビルドしたイメージだけを使ってください。
既設の永続状態を別の承認方式へ切り替える手順ではありません。

1. 対象checkoutのGit HEADを確認し、秘密を含めない私有サイト設定のイメージ欄に
   `foundation-r-cdc-infra-kafka:main-<HEADの先頭12桁>` と
   `foundation-r-cdc-infra-connect:main-<同じ12桁>` を設定します。
   `latest` や `candidate` は認めません。
2. 新規環境は `--env-file "$site" --namespace-config "$namespace" --table-config "$tables" --local-poc plan`
   を実行します。設定JSONのパスは絶対パスです。短期PoCの例外でも両方のローカル
   イメージが `linux/amd64` であること、固定JARにSQL Server Connectorを持ち
   禁止プラグインを持たないこと、隔離した一時コンテナの `java -version` が
   修正レベルを満たすことを確認します。SQLへは接続しません。
3. サイト設定と同じ私有ディレクトリに `local-poc-image-lock.json` を新規作成します。
   1ディレクトリに1サイトとし、方式、完全なGit HEAD、サイト設定のファイル名、
   イメージID二件に結び付けます。所有者のみ読書き可（0600）で、上書きしません。
   旧 `<env-file>.local-poc.json` しかない場合は `LOCAL_POC_IMAGE_LOCK_MIGRATION_REQUIRED`
   で停止します。既存環境を継続するなら対応する元のcheckoutと元の記録を組として保持し、
   別リリースへ移行するなら旧記録・CDC状態の復旧証跡・実行イメージIDを別々に保管して
   運用者が照合した移行手順を準備します。旧ファイルの削除、単純リネーム、再planでの
   置換は行いません。キャンセル時は既存ファイルと稼働環境をそのまま残します。
4. 新しい専用資源では同じ引数に新しい私有継続証跡の `--state-receipt` を追加して `bootstrap` を実行します。CLIはロックの
   二つの不変IDをDockerへ渡し、broker起動 → 全topic事前作成・検査 →
   Connect起動 → ConnectorとtaskのRUNNING確認を実行します。既設切替には使いません。
   CDC継続証跡はイメージロックとは別です。確定位置がまだ読めない場合は停止し、
   合成DMLの到達確認後、再初期化せず `capture-state --state-receipt` で保存します。残りは[設定・初期化手順](../setup/CDC-CONFIGURATION.md)と同じです。

## 合成受入の合否

同一リポジトリの隔離CIで、明示した合成表を対象に初回snapshotと変更を確認します。
Kafka/Connectのイメージ、秘密入力、TLS、ネットワークの検査は、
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
`register --initialize` は、固定イメージ・マウント・実行UIDを照合した専用Connect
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
