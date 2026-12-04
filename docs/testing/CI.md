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
| 品質 | `validate.yml`、`native.yml` | 公開ソース・履歴・契約・静的検査、標準Compose起動、閲覧・監視・閉域バックアップ |
| 保存・処理 | `rustfs.yml`、`iceberg-interoperability.yml`、`archive-multipart.yml`、`evaluation.yml` | S3互換保存、Iceberg V2相互運用、257 MiB原本、処理系と業務SQLの比較 |
| 入力・接続 | `postgresql.yml`、`sqlserver.yml`、`sqlite.yml`、`influx-local.yml`、`telemetry.yml`、`edge.yml` | DB取込、設備データのMQTT・OPC UA・Modbus、Cloudflareの認証境界 |
| CDC | `cdc.yml`、`cdc-infrastructure.yml` | 外部Kafka互換CDCの再生、SQL Serverの変更をKafka・Connectで受けるPoC疎通。完全受入は手動選択 |
| 障害復旧 | `recovery.yml`、`cdc-continuity.yml`、`cdc-consumer-pause.yml`、`cdc-storage-failure.yml`、`cdc-poison.yml`、`cdc-edge-outbox.yml` | 物理復元、閉域での再開、consumer停止、S3障害、入力隔離、合成宛先の復旧 |
| 運用・UI | `alerting.yml`、`observability.yml`、`cdc-ui.yml`、`duckdb-ui.yml` | 通知と復旧、リソース監視、VM指標の集計式、Kafbat UI、DuckDB公式UIのブラウザー受入 |
| 依存管理 | `renovate.yml` | `renovate.json` の検証。依存PRの作成と公開日判定はGitHub Appが担当 |

各ファイルの `on` が起動条件です。GitHubの定義は [`.github/workflows`](../../.github/workflows)、条件の回帰試験は [起動ルールのテスト](../../tests/test_ci_trigger_policy.py) にあります。

| イベント | 何が起動するか |
| --- | --- |
| 作業ブランチにpush | 公開ソース検証。Python単体、Shell・YAML・JSON、SQL、Compose設定、秘密・公開履歴を検査します。Composeは設定を展開し、サービス起動は行いません。 |
| 同一リポジトリから `main` へPR | 公開ソース検証と、変更パスに一致する実動作試験。同じPRの同じワークフローでは、最新の実行が前の実行を取り消します。 |
| `main` にpush・マージ | 公開ソース検証と、変更パスに一致して `push` を購読する実動作試験。各実行ID・試行番号で追跡します。 |
| 手動・定期 | Run workflowボタンがある検査は手動実行できます。Kafbat UIの定期検査は、固定イメージの再評価に使います。閉域CDCの障害シナリオ5件とローカルInfluxDBは関連PRで実行します。 |

外部CDCと閉域CDCの復旧5シナリオは、標準・CDC Compose、`native/Dockerfile`、Native直下の実装と依存、契約、メダリオンSQL、証明書・プロキシのビルド補助、合成ブローカー、シナリオ固有の試験で起動します。GUI、監視、設備テレメトリやDuckDB UIを単独で変更しても、これら6つのCDCワークフローは起動しません。Cloudflare側のoutboxを読む閉域シナリオだけが `native/edge/**` も購読します。

CDC基盤の通常CIは `smoke` を1回、上限15分で実行します。固定イメージを照合し、PoC TLSでSQL Serverの `products` の初期データと追加1件がKafkaに着くことを確かめます。復元や再起動まで確認したい場合は、**Actions → CDC / CDC基盤 KafkaとConnectの隔離受入 → Run workflow** で `main` を選び、`full-verified` または `full-poc` を指定します。完全受入の各方式は直近の合成試験で約19〜26分かかりました。

同じパスを監視する `push` と `pull_request` はYAMLアンカーを共有します。パスを追加するときは、Dockerfileの `COPY`、Composeがマウントする設定、テストが呼ぶスクリプトまで辿り、共有入力と対象外の例を回帰試験に追加します。GitHubはPRでbaseに対する3点差分を使い、パス判定の対象ファイルは先頭3,000件です。大きな一括変更をレビューするときは、必要なワークフローがChecksに表示されているかを確かめます。[GitHubの起動条件とパス判定](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpushpull_requestpull_request_targetpathspaths-ignore)

## 失敗箇所を確認する

1. PRの **Checks** で失敗したジョブを開き、ステップと最初の具体的なエラーを確認します。タイムアウトや取得失敗は対象のレジストリ・版・ジョブを記録します。
2. GitHub Actionsの **Re-run failed jobs** は同じコミットを再検証する操作です。コード、検査の入力、依存の版を修正した場合は、新しいヘッドに紐づく結果を確認します。
3. 対象ワークフローが表示されない場合は `on` のイベントとパスを確認します。手動対応済みのワークフローは、Actionsの **Run workflow** から対象ブランチを選べます。

`main` に必須チェックを追加する場合は、常に起動する品質チェックを候補にします。パス条件で起動しないワークフローを必須にすると、その変更で待機状態のままになります。ジョブ名やワークフローのファイルを変更するときは、リポジトリのRulesetsと既存チェック名を確認します。[GitHubの必須チェックとスキップ](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/skip-workflow-runs)

[ローカル品質検査](../../CONTRIBUTING.md#変更を確認する) · [運用時の受入](../operations/OPERATIONS.md#受入の手順)
