# CDC対象テーブルの設定と初期化（検証中）

<!-- doc-purpose:start -->
> **役割:** 外部JSONでCDC対象表を選び、既存のトピックと変更位置を保ちながら追加を検証する。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当
>
> **読むタイミング:** 対象表を設定で指定し、隔離環境で選択や追加を試すとき。
>
> **前提となる資料:** [Foundation R CDC Infrastructure](<reviews/cdc-infrastructure.md>)
>
> **次に読む資料:** [GitHub Actionsの検査一覧と使い方](<native/CI.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

SQL Serverでどの表をCDCの対象にするかは、バージョン付きの
JSONで指定します。例は `infra/cdc-infrastructure/config/examples/cdc-tables-minimal.json`
と `infra/cdc-infrastructure/config/examples/cdc-tables-multiple.json`、形式は
`infra/cdc-infrastructure/config/schema/cdc-tables-v1.schema.json` にあります。
このファイルは対象表の一覧であり、データ投入アプリの設定や、
下流の整形・配置先を指定する既存のマッピングではありません。

## コードと変更可能な設定の境界

対象データベース、スキーマ、表の選択は外部設定で管理します。データトピック名は選んだ表とトピック接頭辞から導出します。値を変えるたびに実装や実行時の期待テーブル数を更新する必要はありません。合成試験の表と期待値は試験用の入力として扱います。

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
まだ存在しない場合を分けて記録します。トピックの存在はメッセージの
到着やSQL Server CDCの準備完了を証明しません。
既存の状態証跡付き `check`、`check-broker` による復元検査は別です。

## 新しい表を追加するときの履歴

Debeziumはスキーマ履歴を使って変更イベントを解釈します。以前の登録で
対象表だけのDDLを保存していた場合、設定に表を足しただけでは
その表を扱えない場合があります。稼働中のConnectorで履歴方式を
切り替えたり、トピックやoffsetを自動削除したりしないでください。

この段階では、専用CIの新規合成DBだけで、将来対象にする表のスキーマを
初回履歴に含める実験を明示指定できます。DB内に対象外の機密テーブルが
存在しないことが前提です。ローカルの既存環境ではこの指定を拒否します。
[固定版Debezium SQL Serverの説明](https://raw.githubusercontent.com/debezium/debezium/v3.7.1.Final/documentation/modules/ROOT/pages/connectors/sqlserver.adoc)
