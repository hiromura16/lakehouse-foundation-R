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
3.7.1.FinalのKafka Connect workerを評価するものです。既定のCore、既設CDC、
従来のRedpanda受入、実データの取り込み先、配備設定は変更しません。
本手順では社内サーバー、既設のDokploy App、registry、SQL Serverへ接続しません。

対象表の選択と追加を試す手順は [CDC対象テーブルの設定](../configuration.md) にまとめています。

## 起動前に止める条件

* 段階2の[専用SQL契約](cdc-self-contained-design.md)を同じDBと設置IDで読み取り
  照合する。DBAが独立に承認しない限りSQL作成、捕捉再作成、新しいGRANTは行わない。
  旧経路のSQLアカウント、topic、offset、schema history、volumeは流用しない。
* Kafka 4.3.2には標準イメージのJavaだけでは使えない既知の問題がある。
  brokerとConnectの**実際に起動した**JVMそれぞれでJava 21.0.13.1+2以上の
  承認済みJava 21を確認する。バージョン表示だけを攻撃の再現で代用しない。
* Debezium 3.7はKafka Connect 4.3.1でビルドされ、上流のbroker検証も
  4.3.1。4.3.2との互換性および限定SQLロールでのsnapshot/streamは、
  ここで合成環境の実測が通るまで未確認。
* Debezium Connectは公式Quayの `3.7.1.Final` タグで取得する。取得時の
  linux/amd64実体とDebeziumの版を確認し、ダイジェストは証跡に記録する。
  Kafka・JRE・BuildKitは固定参照です。タグのindexが変化した場合は
  `UPSTREAM_CHANGED_INDEX` で停止し、新しい参照へ自動更新しません。
  固定indexの実体、linux/amd64の子manifest、config、実プラットフォーム、
  JREのJava更新版、応答の構造は別々に検査します。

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
条件です。公式メタリンクからのrepomd、updateinfoのSHA-256、取得時の鮮度と
Fedoraの版を確認します。TrivyのDBは更新上限（脆弱性48時間、Java96時間）に加え
配布元の次回更新期限を、Fedoraのupdateinfoは7日以内を条件とします。
取得不能、応答形式の破損、別イメージ、他のOSまたはJARの未評価は停止します。
非Fedora RPM、修正が未公開の問題、低い深刻度、実行時の到達性は、この補完の
範囲外です。Fedora OS全体を評価した、脆弱性がない、とは扱いません。

ConnectのFedora 44側は、Java 25の配布RPM、`krb5-libs`、`gpgme`、`gpgmepp` を
公式アドバイザリに基づき更新します。
[Java 25][fedora-java25] · [Kerberos][fedora-krb5] · [GPGME][fedora-gpgme]

取得するKoji RPMはDockerfileでSHA-256を固定し、Fedora 44の一次鍵だけを入れた
一時鍵DBで署名を検証します。ネットワークを無効にして更新し、
[版台帳](../../infra/cdc-infrastructure/fedora-rpms.lock)に記載した各RPMについて、
承認済みの旧版か修正版であることを照合します。
上流イメージに修正版が入っている場合も、署名を検証した同一版を適用します。
適用後はRPM全体の一覧を照合します。Connectは引き続き別配布のTemurin 21を非rootで実行します。

[fedora-java25]: https://bodhi.fedoraproject.org/updates/FEDORA-2026-31641a5394
[fedora-krb5]: https://bodhi.fedoraproject.org/updates/FEDORA-2026-24d28067b1
[fedora-gpgme]: https://bodhi.fedoraproject.org/updates/FEDORA-2026-8c43d2932a

汎用イメージ検査の判定や除外規則は変更しません。

## 分離と容量

Dokployの構成候補は専用の共通Composeと証明書照合用の追加Composeを、Coreとは異なる
`foundation-r-cdc-poc` プロジェクト／専用Appで評価します。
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

Composeプロジェクト名は `foundation-r-cdc-poc` に変更します。既存クラスタ状態を
引き継げるよう、物理volume・network、Kafkaのtopic接頭辞、Connect workerのgroup、
connector名、登録済み設定の秘密ファイル参照先、OCIイメージ別名の旧識別子は維持します。
`stage3-broker` はKafka内部ネットワークの別名として残し、元のschema history接続先、
brokerの広告アドレス、KRaft投票者アドレスを変えません。これは別クラスタへの移行
ではありません。新旧プロジェクトは同じリソースを参照するため同時起動しないでください。

状態を保存し、旧プロジェクトのコンテナを停止してから、新しいComposeでbrokerのみを
起動し、既存receiptで `check-broker` を実行します。一致後にConnectを起動して
`check` を実行します。失敗時は新プロジェクトのコンテナを停止・削除し、保存した旧
Composeと設定で戻します。共有volume・networkは削除せず、`down -v` は使いません。
稼働環境の変更は別の承認・手順に従います。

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

CIではDebeziumのタグを解決した時点のレイヤーの順序とSHA-256を記録し、
ビルド後にタグの解決結果を再照合します。ビルド結果も同じレイヤーで始まることを
検証し、タグの再公開やレイヤーの不一致を検出した場合はロード前に停止します。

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

[空欄の非秘密テンプレート](../../infra/cdc-infrastructure/site.env.example)を参考に、
実設定はアクセス制限した別ディレクトリの0600ファイルへ写します。
SQLユーザー・パスワードとtruststoreのパスワードは、テンプレートや環境変数の値
ではなく、専用UID 1001だけが読める別のpropertiesファイルを参照します。

* 監査済みの管理registry参照を明示するか、明示的に `--oci-receipt` を選びます。
  OCI receiptは承認を済ませた別保管のJSONで、トップレベルは `kafka` と
  `connect` の二件。各項目のキーは `path`（tarの絶対パス）、
  `archive_sha256`、`manifest`、`config`（それぞれsha256形式）だけです。
  OCI各tarとreceiptは所有者のみ読めることを要求します。
  `plan` は保管tarとSQL入力のメタデータを照合し、SQL入力の内容を読まず、コンテナやregistryには触れません。
  オペレーターが照合済みtarを隔離daemonへ読み込み、承認済みconfigの全64桁を
  含む `foundation-r-cdc-stage3-kafka:oci-<config>` と
  `foundation-r-cdc-stage3-connect:oci-<config>` に命名したうえで
  `verify-local` で別名のLinux/amd64 manifestを照合します。検証する操作ごとに双方の
  アーカイブ検査を繰り返します。不一致への自動fallbackはありません。
* 意図的に新規構築する場合だけ `topics --initialize` と
  `register --initialize` を段階ごとに用います。初回の検査用変更データと
  確定LSN・schema historyを確かめてから `capture-state --state-receipt`
  で私有receiptを新規保存します。同じ名前のファイルは上書きしません。
  復旧ではbrokerだけを起動し、`check-broker --state-receipt` で
  同一クラスタと全topic ID、最新の確定offset recordと保持schema historyの
  完全なハッシュ一致を求めます。schema historyのJSON内にも改行が入るため、
  行数ではなくKafkaのpartition・物理offsetと専用区切りで完全なrecordを
  検証し、値は出力せず生バイトだけでハッシュを計算します。
  CDC Infrastructureの試験上限を超える64件超の履歴も
  不完全な読取りで許可せず停止します。Connectを起動するのはこの後です。
  起動後は `check --state-receipt` でRESTの確定LSN、非空で逆行しない
  offsetとschema historyを別途検査します。同じDBの別系統の設定は触りません。
  復旧点が監査できないときは初期化へ戻らず停止します。
* `write-map --topic-map` は、DB名を含む六つの完全topic名をキーとする
  非公開ファイルを作ります。各項目は段階2の全列と既存Landing先の一致を要求
  し、実brokerのデータtopicもこの集合と一致しなければ停止します。
  Coreの型変換・購読・書込を接続する操作ではありません。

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
2. `scripts/cdc_infrastructure.py --env-file "$site" --legacy-demo --local-poc plan` を実行します。
   ローカルUnixソケットのDockerにある両イメージが `linux/amd64` であることを要求します。
   Connectは起動前の静的検査で、SQL Server Connectorクラスが固定JARにあることと、
   プラグイン領域にOracle Connector・Apicurioのクラスがないことを確認します。
   次に隔離した一時コンテナで、実際の `java -version` が
   既存の修正レベルを満たすTemurin 21であることを検査します。
   SQL接続・資格情報の読み込み・共有ディレクトリのマウントはしません。
3. 成功時の `${site}.local-poc.json` は、Git外の私有 `0600` ファイルです。
   承認方式、完全なGit HEAD、イメージID二件だけを記録し、上書きしません。
   Composeで起動するときは、タグではなくこの二つのIDを使ってください。
   タグの付け替えに起動時点から依存しないためです。次はPoC TLS用ファイル構成での例です。
   既存の検証済みTLS設定の場合は従来どおり対応するoverlayを指定します。

   **Bash / Zsh共通**
   ```sh
   (
       set -eu
       receipt="${site}.local-poc.json"
       CDC_INFRA_KAFKA_IMAGE="$(jq -er '.images.KAFKA_IMAGE' "$receipt")"
       CDC_INFRA_CONNECT_IMAGE="$(jq -er '.images.CONNECT_IMAGE' "$receipt")"
       export CDC_INFRA_KAFKA_IMAGE CDC_INFRA_CONNECT_IMAGE
       docker --host unix:///var/run/docker.sock compose \
           -f compose.cdc.infrastructure.yaml --env-file "$site" \
           --project-name foundation-r-cdc-poc --profile cdc-infrastructure \
           up -d --no-build --pull never
   )
   ```

4. `topics`、`register`、`capture-state`、`check-broker`、`check` にも
   **同じサイト設定と `--local-poc`** を指定します。手順に必要な
   `--initialize` や `--state-receipt` は従来どおり別に指定します。
   plan以降にHEADやタグが指すIDが変わった場合、または稼働コンテナが承認IDで
   起動されていない場合は停止します。同じパスのreceiptを更新して継続する運用では
   ありません。新しい承認は既設状態と分けた新しいPoC環境で行います。

## 合成受入の合否

1. 使い捨てSQL Serverで段階2の既存コードを使用。専用schemaと六つの捕捉
   を確認し、生成した試験アカウントと一時CAを使う。
   同一リポジトリのhosted CIの合成DBだけで、専用readerに必要な二つのCDC
   カタログのobject-level SELECTを与える試験を行います。付与前後の有効権限、
   既存ロール契約、別表・別捕捉の生データとDML拒否を照合します。カタログの
   メタデータ可視性とデータ本体の可視性は別です。この試験は共有DBへの権限付与
   や実サイトの権限設計を認めるものではありません。
2. 実brokerのtopic契約と実Connect workerの版、SQL Server plugin、
   Connectorとtask双方のRUNNINGを確認する。同一登録は無変更、未知設定は停止。
3. 対象の六表に合成行を一件ずつ入れ、六つの実topicごとにキー、全列、
   source DB・schema・table・opを照合する。品目表ではコミットした
   INSERT・UPDATE・DELETEとtombstoneを観測する。初回のみのsnapshotを
   再起動後に再実行しない。
4. 同じ専用状態でConnectのみ、次にbrokerのみを再起動し、相手側の
   コンテナと開始時刻が変わらないこと、既存状態と次のコミットの到達を検査する。
5. コンテナを停止し、同じ専用stateを保持したまま、承認済みOCIから実行
   イメージを冷間ロードする。故意に別の合成イメージをローカル別名に付けた
   場合、起動前に拒否します。その後、合成条件で異常終了コードを返す
   workerの実起動失敗を観測し、その一個だけを除去します。SQLへ接続する
   前にbrokerを再照合して、検証済みの元の構成で新しいコミットの到達を
   確かめます。これは初回リリースの**起動失敗からの構成復旧**であり、異版への
   ダウングレードや、異常なランタイムが状態を書き換えた後の巻き戻しは未検証。オフセットはリセットせず、システム全体の
   exactly-once、障害切替、実サイトのGold到達の保証とは区別する。

この文書の設計記述は実施済みの配備、互換性、復旧、容量の証明ではありません。
実行していない段階、診断された互換性・権限要件の差は未完了として記録します。
生のConnector設定、trace、payload、秘密、SQL識別子をCIログへ出力しません。

参照: [Apache Kafka 4.3.2リリース](https://kafka.apache.org/blog/2026/10/23/apache-kafka-4.3.2-release-announcement/) /
[Apache KafkaのJDK案内](https://kafka.apache.org/blog/2026/11/19/mitigating-cve-2026-114938-java4shell-in-apache-kafka-deployments/) /
[Debezium 3.7リリースノート](https://debezium.io/releases/3.7/release-notes.html) /
[Debezium 3.7.1.Final SQL Server接続の実装](https://github.com/debezium/debezium/blob/v3.7.1.Final/debezium-connector-sqlserver/src/main/java/io/debezium/connector/sqlserver/SqlServerConnection.java)。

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

Debezium 3.7.1.Final のタスク開始ログ向けに、上流が秘匿する全設定キーと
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
