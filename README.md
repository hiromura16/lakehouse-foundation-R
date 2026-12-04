# Lakehouse Foundation R

<!-- doc-purpose:start -->
> **役割:** JVMを使わない標準構成と会社VMへのCompose配備の入口を確認します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** 導入の方法を選ぶとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [Foundation Rの本運用をDocker Composeで始める](<docs/setup/START.md>) / [Docker Composeで隔離PoCを試す](<poc/README.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<docs/DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

MES・ERP・設備の入力原本を保管し、工場別の日次生産、出荷の充足状況、設備の最新値と1分集計を提供するデータレイクハウスです。標準構成は、JVMを使わずに1台のLinux VMで動きます。別の投入アプリとは、配備先VMの受け渡しフォルダーで原本と完了印を照合します。[ファイル受け渡しの契約](docs/setup/SOURCES.md#ファイル受け渡し)

![工場の入力、オンプレの実行と保管、利用・共有の構成](docs/native/images/foundation-r-structure.png)

[プレゼン用PNG（2400×1350）](docs/native/images/foundation-r-structure.png) · [編集できるPowerPoint](docs/presentation/PRESENTATION.md) · [データ経路の説明図](docs/native/images/foundation-r-overview.html) · [技術の役割と採用理由](docs/architecture/ARCHITECTURE.md)

## Docker Composeで本運用する・PoCを試す

| 目的 | 選ぶ構成 | 入口 |
| --- | --- | --- |
| 会社VMで実データを扱う | 本運用の `compose.yaml` と、必要な `deploy/` の追加設定 | [本運用の初回導入](docs/setup/START.md) · [企業プロキシ・CA](docs/setup/COMPANY.md) |
| 架空のデータで動作を試す | 専用のComposeプロジェクトに `poc/compose.yaml` を重ねる | [隔離PoCの手順](poc/README.md) · [会社VMの受入条件](docs/testing/ACCEPTANCE.md) |

## やりたいことから探す

| やりたいこと | 手順 |
| --- | --- |
| 配備と会社のプロキシ・CAを設定する | [Docker Composeと企業ネットワーク](docs/setup/COMPANY.md) |
| ブラウザーで公開した集計を確認する | [集計結果の確認と接続先一覧](docs/operations/GUI.md) |
| Foundation RのKafkaを隔離PoCで確認・操作する | [CDC管理画面](docs/testing/CDC-UI.md) |
| 同じGoldをNotebookで調査する、工場ごとのKPIを探索する | [marimoの日次生産](examples/marimo/README.md) · [Rillの工場別KPI](examples/rill/README.md) |
| アプリと社内Linux VMの状態を見る、ダッシュボードを変更する | [Grafana運用監視](docs/monitoring/MONITORING.md) · [社内VM監視](docs/monitoring/OBSERVABILITY.md) |
| ファイル、PostgreSQL、SQL Server、SQLite、外部Kafkaを接続する | [入出力契約と接続方法](docs/setup/SOURCES.md) |
| 工場のMQTT計測と停止中の再送を試す | [設備テレメトリの接続と受入](docs/operations/TELEMETRY.md) |
| 監視の調査・時系列を追加する | [OpenObserve、InfluxDB、運用ポータル](docs/operations/TOOLS.md) |
| 導入と運用を説明する | [説明スライドとPowerPoint](docs/presentation/PRESENTATION.md) |
| オンプレのGoldをCloudflare Accessで提供する | [オンプレとCloudflare](docs/setup/CLOUDFLARE.md) |
| 公式 DuckDB UI を明示起動で試す（既定はループバック・合成データ専用） | [公式 DuckDB UI 隔離 PoC](docs/testing/DUCKDB-OFFICIAL-UI.md) |
| GoldをアプリやLangChainから参照する | [APIとLangChain](docs/reference/API.md) |
| 工場の夜勤・日勤ごとに公開済みデータを照合する | [シフト照合CLI](docs/operations/SHIFT-REPORT.md) |
| 障害を切り分ける、会社VMで受入試験を行う | [運用とバックアップ](docs/operations/OPERATIONS.md) · [受入手順と合格条件](docs/testing/ACCEPTANCE.md) |
| 設計判断と評価状況を確認する | [構成と採用理由](docs/architecture/ARCHITECTURE.md) · [レイクハウスの設計思想](docs/architecture/DESIGN.md) · [構想と実装の対応](docs/architecture/ROADMAP.md) · [比較試験](docs/testing/EVALUATION.md) |

## AIに渡すため文書を一つにまとめる

cloneしたリポジトリでPython 3.12以上とGitを使います。

**Bash / Zsh共通**

```bash
python3 tools/docs/export-docs.py
```

`~/lakehouse-foundation-r-docs.md` に、現在の `HEAD` にある公開Markdownと説明用HTMLの全文を、目次・元ファイル名・コミットと一緒に保存します。収録元はコミット済みの文書マニフェストと説明用HTMLです。目次から各文書へ移動でき、本文の相対リンクは各元ファイルの位置が基準です。

別のパスに保存するときは `--output` を指定します。再出力で同名ファイルを置き換えるときは `--force` を付けます。

## ファイルを用途から探す

会社VMへの最初の配備は [初回導入](docs/setup/START.md)、稼働確認と異常時の対応は
[日常運用](docs/operations/OPERATIONS.md) を開きます。配備の
標準ファイルはリポジトリ直下の `compose.yaml` です。

| 作業 | コード・設定 | 手順 |
| --- | --- | --- |
| 初回の設定・配備前チェック | `setup/`、`deploy/` | [Docker Composeと企業ネットワーク](docs/setup/COMPANY.md) |
| 日常運用・保全・画面 | `operations/` | [運用ポータル](docs/operations/TOOLS.md) |
| 監視対象・ダッシュボード・通知 | `monitoring/`、`deploy/monitoring/` | [監視とホストVM](docs/monitoring/OBSERVABILITY.md) |
| 隔離PoC・合成データ | `poc/`、`samples/` | [隔離PoC](poc/README.md) |
| 受入試験・障害試験・比較評価 | `tests/`、`evaluation/` | [受入手順](docs/testing/ACCEPTANCE.md) |
| 稼働する処理と接続基盤 | `native/`、`infra/`、`medallion/`、`contracts/` | [構成と業務契約](docs/architecture/ARCHITECTURE.md) |
| 文書生成とソース検査 | `tools/docs/`、`tools/quality/` | [変更と検証](CONTRIBUTING.md) |

[説明資料](docs/presentation/PRESENTATION.md) · [公式リファレンスと採用バージョン](docs/reference/REFERENCES.md)
