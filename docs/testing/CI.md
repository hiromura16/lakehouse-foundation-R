# GitHub Actionsの検査一覧と使い方

<!-- doc-purpose:start -->
> **役割:** 変更内容から起動するワークフローを選び、PRの失敗箇所と再実行の条件を確認する。
>
> **対象読者:** 開発・設計担当 / 運用担当
>
> **読むタイミング:** CIの失敗を調べるときや、ワークフローの起動条件を変更するとき。
>
> **前提となる資料:** [変更する人のための読みやすさと検証規約](<../../CONTRIBUTING.md>)
>
> **次に読む資料:** [運用、バックアップ、受入試験](<../operations/OPERATIONS.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

[Actions](https://github.com/hiromura16/lakehouse-foundation-R/actions) のワークフロー名は `分類 / 検査名` で始まります。PRの **Checks** では、変更した機能に対応するワークフローを開き、失敗したジョブとステップ名を確認します。

| 分類 | ワークフローのファイル名 | 主な検査 |
| --- | --- | --- |
| 品質 | `validate.yml`、`native.yml` | 公開ソース・履歴・契約・静的検査、本運用イメージの境界、隔離PoCの閲覧・監視・閉域バックアップ |
| 保存・処理 | `rustfs.yml`、`iceberg-interoperability.yml`、`archive-multipart.yml`、`evaluation.yml` | S3互換保存、Iceberg V2相互運用、257 MiB原本、処理系と業務SQLの比較 |
| 入力・接続 | `postgresql.yml`、`sqlserver.yml`、`sqlite.yml`、`influx-local.yml`、`telemetry.yml`、`edge.yml` | DB取込、設備データのMQTT・OPC UA・Modbus、Cloudflareの認証境界 |
| CDC | `cdc-infrastructure.yml` | SQL Serverの選択表からKafka・Connectへの合成データ疎通、名前空間と固定イメージの照合。完全受入は手動選択 |
| CDC | `generic-cdc-e2e.yml` | 新規合成SQL ServerからKafka、Raw／Bronze／Quarantine、Trinoへの隔離受入と、境界ごとの障害・専用制御DBの復旧 |
| 障害復旧 | `recovery.yml` | PostgreSQLの物理復元 |
| 運用・UI | `alerting.yml`、`observability.yml`、`cdc-ui.yml`、`duckdb-ui.yml` | 通知と復旧、リソース監視、VM指標の集計式、Kafbat UI、DuckDB公式UIのブラウザー受入 |
| 依存管理 | `renovate.yml` | `renovate.json` の検証。依存PRの作成と公開日判定はGitHub Appが担当 |

各ファイルの `on` が起動条件です。GitHubの定義は [`.github/workflows`](../../.github/workflows)、条件の回帰試験は [起動ルールのテスト](../../tests/test_ci_trigger_policy.py) にあります。

| イベント | 何が起動するか |
| --- | --- |
| PRを開く前の作業ブランチにpush | 事前に試すには[ローカル品質検査](../../CONTRIBUTING.md#変更を確認する)を使います。GitHubで確認するときはDraft PRを開きます。 |
| 同一リポジトリ内のPR | 公開ソース検証をコミット更新ごとに1回起動します。実動作試験は変更パスとワークフローごとの対象ブランチで選ばれます。同じPRの同じワークフローでは、最新の実行が前の実行を取り消します。 |
| `main` にpush・マージ | 公開ソース検証と、変更パスに一致して `push` を購読する実動作試験。各実行ID・試行番号で追跡します。 |
| 手動・定期 | 手動実行できる検査は **Run workflow** から選びます。Kafbat UIの定期検査は、固定イメージの再評価に使います。 |

## 本運用の境界とPoCの動作試験

`native.yml` の同じジョブ内で、本運用イメージとPoCイメージを別のComposeプロジェクトに起動します。本運用側では合成ファイルの不在と `verify` の拒否を照合します。PoC側では合成ジョブ、業務集計、診断画面を確認します。実行先はいずれも使い捨てのGitHub runnerです。[隔離PoC](../../poc/README.md)

## 通常のPRと手動で選ぶ追加試験

公開ソース検証は、Python単体、Shell・YAML・JSON、SQL、Composeの設定、秘密情報と公開履歴を確認します。実際にサービスを起動する試験は、関連するファイルが変わったときに走ります。

汎用CDCの実型テストは同じ必須の公開ソース検証内で、汎用のPython 3.15単体検査とは
別に実施します。実行イメージと同系列のPython 3.13で、固定ハッシュ付きの
`tests/cdc_adapters/requirements.lock` からPyIceberg・PyArrow・Kafkaクライアントの
実ライブラリーを導入します。依存関係や実アダプターのテストが失敗すればジョブも失敗します。
ブローカーやデータベースとの疎通や実環境での運転確認の代わりではありません。

| ワークフロー | 関連する変更で自動実行 | **Run workflow** で選べる追加の試験 |
| --- | --- | --- |
| 設備テレメトリ（`telemetry.yml`） | MQTT、OPC UA、Modbus TCPを各1件（`standard`） | `full` でModbus RTU仮想シリアルとNisshiを使う2件を加えた全6件 |
| 原本のmultipart保存（`archive-multipart.yml`） | SeaweedFSで257 MiB（`seaweedfs`） | `rustfs` で同サイズを確認し、`all` で両方を実行 |
| PostgreSQLの物理復元（`recovery.yml`） | 現行メジャー（`current`） | `previous` で前メジャー、`all` で両方を実行 |

代替ストレージのRustFSとRisingWave–Iceberg V2の相互運用は手動で実行します。
GitHub Actionsで該当ワークフローの **Run workflow** を選ぶと、RustFSの原本保全と再起動、RisingWaveの追記・更新試験を従来どおり実行できます。
標準のSeaweedFS・CDCと物理復元の自動試験は変更していません。

CloudflareのoutboxはCDCとは独立し、対応する `edge.yml` のチェックが走ります。

CDC基盤の通常CIは `smoke` を1回、上限15分で実行します。固定イメージを照合し、PoC TLSで明示選択した合成表のデータがKafkaに着くことを確かめます。表追加とKafka名前空間は手動の `namespace` でも試験でき、同一リポジトリPRの `cdc-namespace` ラベル付き更新でも隔離ジョブを起動します。復元や再起動は **Actions → CDC / CDC基盤 KafkaとConnectの隔離受入 → Run workflow** から `full-verified` または `full-poc` を指定します。この輸送試験だけでは、Icebergへの確定や障害時の配送継続まで確認できません。

`generic-cdc-e2e.yml` は、汎用CDCに関連する変更を含む同一リポジトリのPR
（対象は `main` または `codex/generic-cdc-pg-iceberg`）と手動実行専用です。
pushでは起動しません。使い捨てのGitHubホスト上で、新しい合成表のデータと
障害前後の確定点・保存状態を照合します。Kafka／Connectは同じジョブ内で
Trivy/Fedora検査を通したOCIイメージを使用します。合成ネットワークでの
受入であり、既存TLS試験や現地環境での運転確認は置き換えません。

同じパスを監視する `push` と `pull_request` はYAMLアンカーを共有します。パスを追加するときは、Dockerfileの `COPY`、Composeがマウントする設定、テストが呼ぶスクリプトまで辿り、共有入力と対象外の例を回帰試験に追加します。GitHubはPRでbaseに対する3点差分を使い、パス判定の対象ファイルは先頭3,000件です。大きな一括変更をレビューするときは、必要なワークフローがChecksに表示されているかを確かめます。[GitHubの起動条件とパス判定](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpushpull_requestpull_request_targetpathspaths-ignore)

## 失敗箇所を確認する

1. PRの **Checks** で失敗したジョブを開き、ステップと最初の具体的なエラーを確認します。タイムアウトや取得失敗は対象のレジストリ・版・ジョブを記録します。
2. GitHub Actionsの **Re-run failed jobs** は同じコミットを再検証する操作です。コード、検査の入力、依存の版を修正した場合は、新しいヘッドに紐づく結果を確認します。
3. 対象ワークフローが表示されない場合は `on` のイベントとパスを確認します。手動対応済みのワークフローは、既定ブランチに定義が入った後、Actionsの **Run workflow** から対象ブランチを選べます。

`main` に必須チェックを追加する場合は、常に起動する品質チェックを候補にします。パス条件で起動しないワークフローを必須にすると、その変更で待機状態のままになります。ジョブ名やワークフローのファイルを変更するときは、リポジトリのRulesetsと既存チェック名を確認します。[GitHubの必須チェックとスキップ](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs)

[ローカル品質検査](../../CONTRIBUTING.md#変更を確認する) · [運用時の受入](../operations/OPERATIONS.md#受入の手順)
