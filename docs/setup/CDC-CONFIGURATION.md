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
JSONで指定します。例は `infra/cdc-infrastructure/config/examples/cdc-tables-minimal.json`
と `infra/cdc-infrastructure/config/examples/cdc-tables-multiple.json`、形式は
`infra/cdc-infrastructure/config/schema/cdc-tables-v1.schema.json` にあります。
このファイルは対象表の一覧であり、データ投入アプリの設定や、
下流の整形・配置先を指定する既存のマッピングではありません。

## コードと変更可能な設定の境界

対象データベース、スキーマ、表の選択は外部設定で管理します。指定した表の全列を取得するため、取り込み先への公開が認められた表を選びます。データトピック名は選んだ表とトピック接頭辞から導出します。値を変えるたびに実装や実行時の期待テーブル数を更新する必要はありません。合成試験の表と期待値は試験用の入力として扱います。

## 変更前に対象とトピック名を確認する

**Bash / Zsh共通**

```sh
python3 scripts/cdc_infrastructure.py \
  --table-config infra/cdc-infrastructure/config/examples/cdc-tables-minimal.json \
  validate-config
```

`validate-config` は設定ファイルだけを読みます。DockerやSQL Serverには
接続せず、資格情報も必要ありません。無効にした表を含む設定一覧と、
実際に選ぶ表、期待するトピック名を区別して表示します。
設定に含まれる識別子が機密に当たる環境では、出力を共有しないでください。

既存Linuxホストで従来のenvを使う間は、`--env-file` と
`--table-config` を両方指定します。`plan` で名前と対象、
TLS方式を確認してから使用してください。未設定の場合に全表を購読する
動作はありません。通常の登録経路はSQL ServerのDDLやCDC有効化を
実行しません。表の準備は権限のある担当者が別途行います。

既存の公開デモを以前と同じ契約で検証する用途に限り、
`--legacy-demo` を明示できます。従来の下流マッピングを保持する
互換経路で、通常のテーブル選択の既定値ではありません。
どちらの指定もない実行と、両方を同時に指定した実行は拒否されます。

## トピックとConnectorの役割

Connectの設定・offset・statusとDebeziumのスキーマ履歴は基盤用です。
対象表のCDCイベントは別トピックに入り、その期待名は表一覧から求めます。
基盤トピックの一部が欠けた状態は初期化で修復しません。初回に
`topics` を明示初期化するときは、既存の対象を照合したうえで
不足分だけ作成します。`register` は未登録時に限り、明示初期化で
登録します。既存Connectorの違いを見つけても自動更新しません。

対象表トピックの事前作成が既定です。Connectによる作成を選ぶ場合は
対象表JSONを明示したうえで、Composeに渡す非秘密のenvに
`CDC_INFRA_CONNECT_TOPIC_CREATION_ENABLE=true` を設定します。
Broker自身の包括的な自動作成は禁止のままです。実行中のBrokerと
Connectの設定が一致しなければ、登録を拒否します。
隔離試験の明示テーブル追加では、事前作成モードを使います。
Connect自動作成は新規データ向けです。トピック喪失の検知・復旧の証明ではありません。履歴付きの厳密な検査では従来どおり、保存したTopic IDを照合してください。

`check` のテーブル選択つき経路は読み取り専用です。
Connector未登録・停止、基盤トピック欠損、選択したデータトピックが
まだ存在しない場合を分けて記録します。事前作成モードでデータトピックが
欠ける場合、`check` は終了コード1を返します。Connectによる作成モードでは
初回イベントを待つ未生成の状態を許容します。トピックの存在はメッセージの
到着やSQL Server CDCの準備完了を証明しません。
既存の状態証跡付き `check`、`check-broker` による復元検査は別です。

## 新しい表を追加するときの履歴

Debeziumはスキーマ履歴を使って変更イベントを解釈します。以前の登録で
対象表だけのDDLを保存していた場合、設定に表を足しただけでは
その表を扱えない場合があります。稼働中のConnectorで履歴方式を
切り替えたり、トピックやoffsetを自動削除したりしないでください。

この段階では、専用CIの新規合成DBだけで、将来対象にする表のスキーマを
初回履歴に含める実験を明示指定できます。DB内に対象外の機密テーブルが
存在しないことが前提です。ローカルの既存環境ではこの指定を拒否します。隔離受入では追加後の変更イベントを確認します。追加前から存在する行が必要な場合は、別途スナップショットの手順を用意してください。
[固定版Debezium SQL Serverの説明](https://raw.githubusercontent.com/debezium/debezium/v3.7.1.Final/documentation/modules/ROOT/pages/connectors/sqlserver.adoc)

## 初期導入で使う設定

### 初めて読む人へ

CDCは、データベースで行が追加・変更・削除されたことをKafkaへ届ける仕組みです。
設定フォルダーには「どのデータベースや表を読むか」と「変更をどこへ届けるか」を記録します。
パスワードは専用フォルダーに保管します。接続したい表と接続先を管理者に確認してから、
下の初期設定を作ってください。すでにCDCが動いている場合は、先に配置監査を使います。

### 構築担当者向け

設定ルートは `--config-root`、`FOUNDATION_R_CDC_CONFIG_HOME`、
`$XDG_CONFIG_HOME/foundation-r/cdc`、`$HOME/.config/foundation-r/cdc` の順で解決します。
各設定パスは絶対パスで指定します。現在の作業ディレクトリから設定を探索しません。
[XDG Base Directory Specification](https://specifications.freedesktop.org/basedir/latest/)

**Bash / Zsh共通**

```sh
python3 -m setup.cdc_setup --help
python3 -m setup.cdc_setup init
python3 -m setup.cdc_setup audit --help
```

`init` は所有者専用の設定フォルダーと対象表サンプルを作ります。
`audit` は指定したファイルの所有者・権限・推奨先を調べます。
既存ファイルの上書き、資格情報の生成、稼働サービスの操作は行いません。
設定ルート直下に、[正本の例](../../infra/cdc-infrastructure/config/examples/cdc-operator-example.json)を
参考に `config.json` を配置します。正本から参照する設定ファイルは、設定ルートを基準とする相対パスです。

| 設定・ファイル | 入れる内容 |
| --- | --- |
| `config.json` | 環境設定ファイル、対象表JSON、Kafka名前空間JSONへの参照 |
| 環境設定ファイル | SQL Serverのホスト、ポート、DB、TLS設定、資格情報ファイルへのパス、イメージ参照、KRaftクラスタID |
| 対象表JSON | キャプチャ対象のDB、スキーマ、表 |
| [Kafka名前空間JSON](../../infra/cdc-infrastructure/config/examples/cdc-namespace-example.json) | Composeプロジェクトと資源名の接頭辞、Broker別名とポート、KRaftポートとノードID、Connectループバックポート、Connector名とグループ、基盤トピック名、データトピックの接頭辞、保持期間と容量、CPU、メモリ、JVMヒープ、ログ保持量 |
| `secrets/` | SQL Serverの資格情報と、証明書照合を使うときのトラストストア |
| `$XDG_DATA_HOME/foundation-r/cdc/receipts/` | CDC状態の証跡。XDG変数が空のときは `$HOME/.local/share` が基点 |
| XDG状態・キャッシュ・runtime領域 | ログや一時ファイルの配置監査で使う分類 |

CDCで使う
SQLの資格情報ファイルとトラストストアは `secrets/` 配下の絶対パスで指定します。
設定は所有者専用のディレクトリに置き、他の利用者が変更できない権限にします。

## 日常運用で使う確認

### 初めて読む人へ

`plan` では、読む予定の表とKafkaの行き先を確認できます。`check` では、接続と
トピックの状態を確認できます。結果を変更前の記録と比べれば、予期しない接続先や
名前の変更に気づけます。初期導入のコマンドを日常的に繰り返す必要はありません。

### 運用担当者向け

**Bash / Zsh共通**

```sh
python3 scripts/cdc_infrastructure.py plan
python3 scripts/cdc_infrastructure.py check
python3 scripts/cdc_infrastructure.py diff
```

`plan` は検証した接続先と `compose_non_secret_variables` を返します。通常は
CLIがこの非秘密な名前空間設定をComposeへ渡します。直接Composeを使う復旧作業では
この設定をCLIのサイト設定ファイルへ混ぜず、別途環境変数として渡し、明示した
Compose project・永続資源と一致することを確認してください。

## 空クラスタの初回構築

新規環境には `dwh_poc` の `dbo.sample_records` を参照する最小設定例があります。
これは調整可能なサンプルです。明示したサイトDBと表設定DBは一致が必要です。
名前空間・サイト設定・対象表・承認済みイメージと、先に有効化済みの合成CDC表を
用意します。次は標準のXDG設定で不変の承認済みレジストリ参照を使う例です。

**Bash / Zsh共通**

```sh
python3 scripts/cdc_infrastructure.py plan
python3 scripts/cdc_infrastructure.py --state-receipt "$receipt" bootstrap
python3 scripts/cdc_infrastructure.py check
```

`bootstrap` は新規の明示名前空間、空broker、Connect未起動とトピック自動作成無効を
要求します。`receipt` には事前に準備した私有の証跡ディレクトリ内に、まだ存在しない絶対パスを指定します。broker → readiness → 全内部・データtopicの作成と検査 → Connect →
readiness → 登録 → ConnectorとtaskのRUNNING、の順です。brokerとConnectを同時に
`up` しません。不足がある既存クラスタを検出したときは
`TOPICS_INCOMPLETE_NO_REPAIR` で停止し、期待・実在・不足・既存データのtopic名と
判断理由を示します。トピック名は機密性のある識別子になりうるので、その出力は
運用環境外に転送しないでください。不足内部topicを作り直さず、元の名前空間・
状態の復元を確認します。Kafka 4.3.2が正常な空一覧として返す空行はtopicに数えません。
読み取り失敗や不正な一覧は空と見なさず停止します。
`bootstrap` の再実行は既存資源を使い回す操作ではありません。topic作成前に停止して
brokerだけが残った場合も、既存資源がある状態で繰り返し実行しないでください。
合成試験で再受入する場合は、残った試験資源を保持したまま、別の使い捨て環境で
初回構築からやり直せます。実運用や所有が不明な資源には適用しません。
全topic作成後に
Connect起動前で止まった場合は、運用者が同じロック・broker・ボリュームであることを
確認し、同じ設定の `topics`（`--initialize` なし）で全topicを読み取り照合します。
すべて揃う場合だけ、同じ承認済みIDを使ってConnectサービスだけを `up --no-deps`
し、初回のみ `register --initialize` へ進みます。不足があれば補完せず停止します。
この手動継続では他のDocker操作を同時に行わず、コンテナやvolumeは削除しません。

確定済みの変更を最大120秒待ちます。新しい確定変更がない等の理由で
継続証跡を書けなかった場合は成功にせず `CDC_BOOTSTRAP_STATE_NOT_CAPTURED` で
止まります。残った稼働資源を再初期化せず、最初の合成INSERT／UPDATE／DELETEの
到達を確認してから `capture-state --state-receipt <私有ファイルの絶対パス>`
で継続証跡を作成します。
brokerだけを再起動した状態で `check-broker`、Connect再起動後に `check` の
両方を同じ証跡で照合し、新しい変更が届くことを再確認します。
任意の[Kafbat UI](../testing/CDC-UI.md)は最後に同じ名前空間設定で起動します。

`check` と `diff` は稼働中の名前空間と設定を照合します。ConnectのRESTは
コンテナ内のループバックに限定し、Kafkaの内部ネットワークは公開しません。
CPU・メモリ、JVMヒープ、ログのローテーションは配備先の容量に応じて変更します。
ヒープの下限と上限を順に指定し、上限はコンテナのメモリ上限より小さく設定します。
データトピックの容量上限はバイト単位です。`-1` はサイズによる期限を設けない設定です。
Kafkaのパーティション数、レプリカ数、基盤トピックの保持方式は単一ノードPoCの契約です。
[Apache Kafka 4.3のBroker設定](https://kafka.apache.org/43/configuration/broker-configs/)

既存環境の同じ資源を引き続き使う場合は
[既存の名前空間例](../../infra/cdc-infrastructure/config/examples/cdc-namespace-existing.json)と
実際の構成を照合します。名前空間を変更する場合は、新規の専用プロジェクトと
ボリュームを用意します。既存のConnector、履歴、offset、保存済み証跡の移し替えは
別途手順を定めて実施してください。証跡に結び付いた設定やトピックIDが合わない場合、
復元検査は停止します。


## 隔離環境での再受入

会社・本番・共有Dockerを使わず、使い捨てのLinux/amd64ランナーを用意します。
SQL Serverは合成データ専用、接続先・ネットワーク・ポート・Compose projectと
ボリュームは試験が所有するものだけに限定します。既存環境を探して使い回しません。
イメージ取得や検証に失敗した場合は停止し、タグの付け替えやローカルPoCへの降格で
合格扱いにしません。

1. **新規環境**。承認済みのdigestまたはOCI証跡でKafkaとConnectを用意します。
   合成SQLの `dwh_poc.dbo.sample_records` をあらかじめCDC対象にし、専用の
   CFG・Compose名・資源名・KRaft UUID・私有証跡パスを用意します。
   合成SQLへの経路だけを許可し、Kafka/controller/Connectはホストに公開しません。
   開始前に `plan` で期待topicと設定の一致だけを確認します。初回コマンドの
   実行中はbrokerが先に起動し、期待する全内部・対象データtopicが揃う前に
   Connectコンテナが存在しないことを観測します。合成DMLを確定させ、登録後に
   ConnectorとtaskがRUNNING、`check` が成功し、状態記録が作られることを確認します。
   起動コンテナの実行ID／manifestは承認済み記録と照合します。ローカルPoCを試す
   場合も、操作者が個別に認めた閉域の別VMでだけ行い、CIでは行いません。
2. **旧名前空間での継続**。基準コミット
   `f114649178a09f2028535009ffe66d2155c31c18` の専用checkoutと、その時点で
   外部承認済みの元のイメージ・設定で、別の合成クラスタを作ります。同じ合成行に
   INSERT／UPDATE／DELETEを行い、既定の照合方法で全topic ID、offsetとcommit LSN、
   schema history終端を読み、`capture-state` で私有証跡を残します。旧状態を候補側で
   再作成・再承認して代用しません。既存のCompose名、broker alias、内部topic、data
   prefix、Connector、group、読み取り専用資格情報の参照先を候補側でも明示します。
   旧コンテナを停止したあと、元のvolume・networkを保持して候補のbrokerだけを起動し、
   `check-broker --state-receipt` を実行します。合格時だけ候補のConnectを起動し、
   `check --state-receipt` を実行します。再起動後の別の合成INSERT／UPDATE／DELETEが
   同じtopic IDへ到達し、LSNが前進して過去の履歴を再作成していないことを確認します。
   失敗時は後続操作を止め、保存した元の構成と検証済みの状態へ戻す手順を確認します。
3. **Kafbat UI**。前二項の継続証跡と、固定されたLinux/amd64イメージの承認範囲を
   確認してから、対象の名前空間JSONをUIに渡します。閉域PoC例外は無条件の脆弱性合格や
   新規の実環境利用承認ではありません。別Composeおよびループバック公開だけを確認し、
   ログイン前は拒否、ログイン後はtopic・offset・consumer group・lagを読み取れる
   ことを検査します。認証値・SQLデータ・サイト識別子は成果物に含めません。

通常のhostedスモークは旧デモ名の使い捨てbrokerで、実Kafkaの空一覧の判定と、
Connectコンテナが作成される前に必要なtopic一式が揃うことを照合します。
明示した名前空間の表追加試験とは別で、ローカルPoCのイメージ固定記録や
`bootstrap` コマンドの一連の実行を証明するものではありません。

既存のhostedスモーク、名前空間の表追加試験、既存互換名での再起動試験はそれぞれ
異なる証拠です。この節の「候補CLIでの初回構築」と「基準版が作った状態からの
継続」を実行していない場合は別々に未確認と記録し、置き換えません。
