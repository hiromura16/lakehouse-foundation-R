# 目的・読者から探す文書マニフェスト

<!-- doc-purpose:start -->
> **役割:** 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。
>
> **対象読者:** 初めて使う人 / 基盤構築担当 / データ利用担当 / 開発・設計担当 / 運用担当 / 評価・報告担当
>
> **読むタイミング:** 必要な文書を探すときや、文書の追加・改名時に登録を更新するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** 目的別一覧から必要な資料を選びます。
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

この一覧は公開Markdown全件の道案内です。「前提」は先に確認する文書、「次」は読み終えた後の候補です。
実際の操作はリンク先で成功条件まで確認します。templateは社内へコピーして記入する雛形、referenceは照合資料です。

## 目的から探す

### 01 入口・学習

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [Lakehouse Foundation R](<../README.md>) | JVMを使わない標準構成と会社VMへのCompose配備の入口を確認します。 | 導入の方法を選ぶとき。 | active |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 | 必要な文書を探すときや、文書の追加・改名時に登録を更新するとき。 | reference |
| [アーキテクチャと業務契約](<architecture/ARCHITECTURE.md>) | コンポーネントの役割と採用理由、業務契約と公開世代を確認します。 | 実装を理解・変更するとき。 | active |
| [レイクハウスの設計思想](<architecture/DESIGN.md>) | データの保存、品質、所有、AI利用の考え方をFoundation Rの実装と照らし合わせます。 | 設計判断を理解するときや、用途に合わせて構成を変更するとき。 | active |
| [Grafanaの稼働監視を設定ファイルで管理する](<monitoring/MONITORING.md>) | PrometheusとGrafanaの監視対象・パネルを変更します。 | 起動確認や監視対象の変更時。 | active |
| [データ閲覧と管理画面を追加する](<operations/GUI.md>) | 運用者がGoldと公開世代を確認する画面を用意します。 | ブラウザーで実データと運用状態を確認するとき。 | active |
| [運用、バックアップ、受入試験](<operations/OPERATIONS.md>) | 障害対応、状態の保全と合成データでの受入を行います。 | 導入先で検証・運用するとき。 | active |
| [説明スライド](<presentation/PRESENTATION.md>) | 概要、データの流れ、構成と配備を説明する資料です。 | チームへ導入概要を説明するとき。 | active |
| [認証付きAPIとLangChain](<reference/API.md>) | 固定API操作とスナップショットを根拠にしたLangChain利用を確認します。 | 分析やAIのツールを実装するとき。 | active |
| [公式リファレンスと採用バージョン](<reference/REFERENCES.md>) | 固定した版と公式仕様への参照を調べます。 | 採用版の理由や更新差分を調べるとき。 | active |
| [Docker Composeと企業ネットワーク](<setup/COMPANY.md>) | Git・Docker・BuildKitの通信を準備し、配備先VMで直接起動します。 | 会社環境の準備と配置時。 | active |
| [Compose配備モードの合成プラン](<setup/COMPOSE-MODES.md>) | 既存Composeを合成値だけで展開し、配備モードごとの差を確認する。 | Composeの配備構成を選ぶ前、またはレシピ変更をレビューするとき。 | active |
| [ファイル・SQL・Kafka・設備の入力契約](<setup/SOURCES.md>) | ファイル・SQLバッチ・Kafka・設備の入力契約を確認します。 | 外部ソースを接続するとき。 | active |
| [Foundation Rの本運用をDocker Composeで始める](<setup/START.md>) | 本運用をDocker Composeで配備し、監視を確認して承認済みの入力を接続します。 | 初めて起動するとき。 | active |
| [会社VMの受入手順と合格条件](<testing/ACCEPTANCE.md>) | 導入後の検査を観測できる合格条件と照合します。 | 配置前の確認と受入時。 | active |
| [公式 DuckDB UI 2.0.1 の隔離 PoC（実験的）](<testing/DUCKDB-OFFICIAL-UI.md>) | 公式 DuckDB UI を合成データで試し、起動、公開範囲とライブ連携の制約を整理する。 | 標準環境を変えず、隔離 PoC で公式画面と SQL を確認するとき。 | active |
| [Docker Composeで隔離PoCを試す](<../poc/README.md>) | 本運用と分けた環境を作り、合成入力・集計と診断画面を試します。 | PoCで合成入力の取込や画面を最初に確認するとき。 | active |

### 02 設計・仕様

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [構想と実装の対応](<architecture/ROADMAP.md>) | 設計上の目的と稼働する機能、評価候補を確認します。 | 技術選定や追加構成を検討するとき。 | active |

### 03 データ・操作

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [工場のシフト暦で公開結果を照合する](<operations/SHIFT-REPORT.md>) | 公開世代のSilverを工場の現地シフト暦と照合し、実績・停止報告の根拠を保存します。 | 夜勤・日勤の集計を、同じ公開世代のまま再照合するとき。 | active |
| [工場テレメトリの接続と受入](<operations/TELEMETRY.md>) | 設備のMQTTを集め、Kafka経由の再送とGreptimeDBの時系列検索を検証します。 | 合成の設備テレメトリを隔離環境で検証するとき。 | active |
| [日次生産Goldをmarimoで再現する](<../examples/marimo/README.md>) | 承認済みのGoldを別環境で確認し、工場別の日次生産と歩留まりを再集計します。 | 入力のハッシュと公開世代を固定し、調査を他の担当者と再現するとき。 | active |
| [Rillで工場別の日次生産を探索する](<../examples/rill/README.md>) | 承認した日次生産Goldから、工場と期間を切り替えてKPIを確認します。 | 計画、実績、歩留まりを工場と日付で探索するとき。 | active |
| [合成入力を最初に作る](<../samples/README.md>) | 実データを使わずに最初の6契約素材を生成し、出力と後続処理の境界を確認する。 | 空の検証用landingに小さい固定条件の合成入力を初めて用意するとき。 | active |

### 04 構築・運用

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [基盤リソース監視とObservability比較PoC](<monitoring/OBSERVABILITY.md>) | 社内Linux VMをGrafanaとOpenObserveで監視し、隔離cgroupの指標と収集方式を比較する。 | 合成環境で監視を追加し、次の比較段階を計画するとき。 | active |

### 04 配備・接続

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [CDC対象テーブルの設定と初期化](<setup/CDC-CONFIGURATION.md>) | CDC対象表、名前空間、環境別設定の保存先を決める。 | 専用CDCのPoCを準備し、設定や稼働資源を照合するとき。 | reference |
| [オンプレとCloudflareをつなぐ](<setup/CLOUDFLARE.md>) | Cloudflare TunnelとAccessで承認済みGoldを読み取る経路を配備します。 | オンプレの業務集計を拠点外の承認済みアプリへ提供するとき。 | active |
| [CDC Control DBの限定運用](<../infra/cdc_control/README.md>) | 専用PostgreSQL制御DBの権限分離、導入、診断、バックアップと復旧の手順を確認する。 | 隔離PoCでCDC制御DBの準備や復旧手順を確認するとき。 | reference |

### 05 運用・検証

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [汎用CDCの構成・運用・隔離受入](<operations/GENERIC-CDC.md>) | 汎用CDCのデータ経路、導入・保全・診断の境界と隔離Hostedの実測結果を確認する。 | 汎用CDCの導入・障害対応を計画するとき、または合成受入と本運用の差をレビューするとき。 | active |
| [運用ポータルと追加ツール](<operations/TOOLS.md>) | OpenObserve、InfluxDBの設置と初回操作を確認します。 | 監視調査、設備時系列を追加するとき。 | active |
| [CDC基盤CI：OCIビルド、セキュリティ、機能受入の分離](<testing/CDC-CI.md>) | 同一OCIの暗号化受け渡し、独立した検査、集約チェックの条件を整理する。 | 隔離CIを設定するときや、セキュリティと機能受入の結果を区別するとき。 | active |
| [標準CDCのRawから隔離復元する](<testing/CDC-SHADOW.md>) | 汎用CDCの確定済みRawを、元環境から分離して照合する。 | 固定したRawスナップショットからの復元を、稼働中の保存先に影響を与えず検証するとき。 | active |
| [Foundation R CDCのKafka管理画面（PoC）](<testing/CDC-UI.md>) | 独立した管理UIの認証付き構成と隔離受入の条件を説明する。 | Foundation R専用Kafkaのtopic・offset・lagをPoCで確認するとき。 | active |
| [ネイティブ処理系の比較試験](<testing/EVALUATION.md>) | Sail、RisingWave、GreptimeDB、DataFusion、Ballista、Cometを合成データで起動・検証します。 | ネイティブ製品を分けて実行し、結果を確認するとき。 | active |

### 06 開発・レビュー

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [変更する人のための読みやすさと検証規約](<../CONTRIBUTING.md>) | 読みやすいコード・コメント・CLI説明と、専用uv環境での品質検査規約を揃える。 | コードや文書を変更する前と、差分をレビューに出す前。 | active |
| [承認済みGoldの送信待ち台帳（オフライン試作）](<architecture/GOLD-OUTBOX.md>) | 承認済み成果物のローカル保存、リモート確定とローカルACKの分離を確認する。 | WAN復旧時のGold外部配送を設計するとき。 | active |
| [リポジトリのソフトウェア・スクリプト資産台帳](<architecture/REPOSITORY-SOFTWARE-CATALOG.md>) | 責務・由来・配備境界・未確認箇所を静的証跡からたどる。 | 構成変更、依存更新、初回の資産確認を行うとき。 | reference |
| [Foundation R CDC Infrastructure](<reviews/cdc-infrastructure.md>) | Kafka、Connect、実行イメージの検証と復旧の境界を整理する。 | CDC基盤の隔離環境と配布物をレビューするとき。 | reference |
| [内包CDCの受入と配布物の復旧](<reviews/cdc-self-contained-acceptance.md>) | 連結試験、成果物の復元、WAN断、後続PRの合格条件を定める。 | 試験やサイト受入を計画するとき。 | reference |
| [ADR: Foundation Rに閉じたCDC取り込みを追加する](<reviews/cdc-self-contained-adr.md>) | 内包CDCを任意構成として追加する理由、代案、取り消し条件を整理する。 | 追加構成の採否と責務を設計するとき。 | reference |
| [Foundation R内包CDCの現状と設計差分](<reviews/cdc-self-contained-design.md>) | 現行の証拠と未実装範囲を区別し、追加する契約と配置を確認する。 | SQL、topic、配備の後続差分を作る前。 | reference |
| [内包CDCの権限境界と否定試験](<reviews/cdc-self-contained-threat-model.md>) | SQLとKafkaを主体別に許可し、異なる権限と入力を否定試験で検証する。 | 権限や公開境界を設計・レビューするとき。 | reference |
| [2026年12月3日 Foundation Rの更新記録](<reviews/updates-2026-12-03.md>) | 11月30日から12月3日までの変更、導入への影響、PRの扱いと検証根拠を追えるようにする。 | 前回確認した版から更新するときや、PRのマージ根拠を見直すとき。 | reference |
| [2026年12月4日 Foundation Rの更新記録](<reviews/updates-2026-12-04.md>) | 文書の一括出力とCDC短期PoCの変更、検証結果、残っている受入を記録する。 | 12月4日の変更やCDC短期PoCの受入状況を確認するとき。 | reference |
| [アクセス行列: 通常利用・ローカル業務継続・緊急管理](<reviews/zero-trust-compose-access-matrix.md>) | アプリ別の認証、認可、ネットワーク、障害時の境界を定める。 | Foundation Rの配備とアクセス分離を設計・レビューするとき。 | active |
| [ADR: ローカル優先と配備・アクセス境界の分離](<reviews/zero-trust-compose-adr.md>) | ローカル優先の設計選択、代案、および取り消せる条件を記録する。 | Foundation Rの配備とアクセス分離を設計・レビューするとき。 | active |
| [Foundation Rのゼロトラスト・Compose・WAN断耐性の差分レビュー](<reviews/zero-trust-compose-gap-analysis.md>) | 追跡済み構成を棚卸しし、オンプレの自律運転を守る設計と段階的な受入条件を決める。 | Composeの配備モードや人アクセス、WAN断耐性の変更を設計・レビューするとき。 | active |
| [宣言台帳: Compose資源・イメージ・供給元](<reviews/zero-trust-compose-inventory.md>) | 追跡済みComposeの資源、上限と外部供給の前提を確認する。 | Foundation Rの配備とアクセス分離を設計・レビューするとき。 | active |
| [脅威と受入試験の対応表](<reviews/zero-trust-compose-threat-test.md>) | 障害・認証・データ保全上の脅威から合格証拠までを追跡する。 | Foundation Rの配備とアクセス分離を設計・レビューするとき。 | active |
| [WAN断の継続・容量・再送設計](<reviews/zero-trust-compose-wan-recovery.md>) | WAN断中のローカル処理、容量の仮定、復旧時の再送と検証を設計する。 | Foundation Rの配備とアクセス分離を設計・レビューするとき。 | active |
| [GitHub Actionsの検査一覧と使い方](<testing/CI.md>) | 変更内容から起動するワークフローを選び、PRの失敗箇所と再実行の条件を確認する。 | CIの失敗を調べるときや、ワークフローの起動条件を変更するとき。 | active |

### CDC

| 文書 | 何のために読むか | 読むタイミング | 区分 |
| --- | --- | --- | --- |
| [PostgreSQL: gosuのみ差し替える候補](<../infra/cdc-infrastructure/postgres-gosu/README.md>) | 公式PostgreSQLイメージの設定を残すgosu更新案と、採用前に必要な確認を整理する。 | 隔離試験で候補イメージの真正性、脆弱性、起動・再起動を確認する前。 | reference |

## 読者から探す

### CDC基盤の運用担当者

| 文書 | 目的 |
| --- | --- |
| [CDC基盤CI：OCIビルド、セキュリティ、機能受入の分離](<testing/CDC-CI.md>) | 同一OCIの暗号化受け渡し、独立した検査、集約チェックの条件を整理する。 |
| [Foundation R CDCのKafka管理画面（PoC）](<testing/CDC-UI.md>) | 独立した管理UIの認証付き構成と隔離受入の条件を説明する。 |

### セキュリティ・レビュー担当

| 文書 | 目的 |
| --- | --- |
| [PostgreSQL: gosuのみ差し替える候補](<../infra/cdc-infrastructure/postgres-gosu/README.md>) | 公式PostgreSQLイメージの設定を残すgosu更新案と、採用前に必要な確認を整理する。 |

### データ利用担当

| 文書 | 目的 |
| --- | --- |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 |
| [工場のシフト暦で公開結果を照合する](<operations/SHIFT-REPORT.md>) | 公開世代のSilverを工場の現地シフト暦と照合し、実績・停止報告の根拠を保存します。 |
| [公式 DuckDB UI 2.0.1 の隔離 PoC（実験的）](<testing/DUCKDB-OFFICIAL-UI.md>) | 公式 DuckDB UI を合成データで試し、起動、公開範囲とライブ連携の制約を整理する。 |
| [日次生産Goldをmarimoで再現する](<../examples/marimo/README.md>) | 承認済みのGoldを別環境で確認し、工場別の日次生産と歩留まりを再集計します。 |
| [Rillで工場別の日次生産を探索する](<../examples/rill/README.md>) | 承認した日次生産Goldから、工場と期間を切り替えてKPIを確認します。 |
| [合成入力を最初に作る](<../samples/README.md>) | 実データを使わずに最初の6契約素材を生成し、出力と後続処理の境界を確認する。 |

### 初めて使う人

| 文書 | 目的 |
| --- | --- |
| [Lakehouse Foundation R](<../README.md>) | JVMを使わない標準構成と会社VMへのCompose配備の入口を確認します。 |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 |
| [アーキテクチャと業務契約](<architecture/ARCHITECTURE.md>) | コンポーネントの役割と採用理由、業務契約と公開世代を確認します。 |
| [レイクハウスの設計思想](<architecture/DESIGN.md>) | データの保存、品質、所有、AI利用の考え方をFoundation Rの実装と照らし合わせます。 |
| [Grafanaの稼働監視を設定ファイルで管理する](<monitoring/MONITORING.md>) | PrometheusとGrafanaの監視対象・パネルを変更します。 |
| [データ閲覧と管理画面を追加する](<operations/GUI.md>) | 運用者がGoldと公開世代を確認する画面を用意します。 |
| [運用、バックアップ、受入試験](<operations/OPERATIONS.md>) | 障害対応、状態の保全と合成データでの受入を行います。 |
| [認証付きAPIとLangChain](<reference/API.md>) | 固定API操作とスナップショットを根拠にしたLangChain利用を確認します。 |
| [公式リファレンスと採用バージョン](<reference/REFERENCES.md>) | 固定した版と公式仕様への参照を調べます。 |
| [Docker Composeと企業ネットワーク](<setup/COMPANY.md>) | Git・Docker・BuildKitの通信を準備し、配備先VMで直接起動します。 |
| [Compose配備モードの合成プラン](<setup/COMPOSE-MODES.md>) | 既存Composeを合成値だけで展開し、配備モードごとの差を確認する。 |
| [ファイル・SQL・Kafka・設備の入力契約](<setup/SOURCES.md>) | ファイル・SQLバッチ・Kafka・設備の入力契約を確認します。 |
| [Foundation Rの本運用をDocker Composeで始める](<setup/START.md>) | 本運用をDocker Composeで配備し、監視を確認して承認済みの入力を接続します。 |
| [会社VMの受入手順と合格条件](<testing/ACCEPTANCE.md>) | 導入後の検査を観測できる合格条件と照合します。 |
| [Docker Composeで隔離PoCを試す](<../poc/README.md>) | 本運用と分けた環境を作り、合成入力・集計と診断画面を試します。 |
| [合成入力を最初に作る](<../samples/README.md>) | 実データを使わずに最初の6契約素材を生成し、出力と後続処理の境界を確認する。 |

### 基盤構築担当

| 文書 | 目的 |
| --- | --- |
| [Lakehouse Foundation R](<../README.md>) | JVMを使わない標準構成と会社VMへのCompose配備の入口を確認します。 |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 |
| [アーキテクチャと業務契約](<architecture/ARCHITECTURE.md>) | コンポーネントの役割と採用理由、業務契約と公開世代を確認します。 |
| [レイクハウスの設計思想](<architecture/DESIGN.md>) | データの保存、品質、所有、AI利用の考え方をFoundation Rの実装と照らし合わせます。 |
| [承認済みGoldの送信待ち台帳（オフライン試作）](<architecture/GOLD-OUTBOX.md>) | 承認済み成果物のローカル保存、リモート確定とローカルACKの分離を確認する。 |
| [リポジトリのソフトウェア・スクリプト資産台帳](<architecture/REPOSITORY-SOFTWARE-CATALOG.md>) | 責務・由来・配備境界・未確認箇所を静的証跡からたどる。 |
| [Grafanaの稼働監視を設定ファイルで管理する](<monitoring/MONITORING.md>) | PrometheusとGrafanaの監視対象・パネルを変更します。 |
| [基盤リソース監視とObservability比較PoC](<monitoring/OBSERVABILITY.md>) | 社内Linux VMをGrafanaとOpenObserveで監視し、隔離cgroupの指標と収集方式を比較する。 |
| [汎用CDCの構成・運用・隔離受入](<operations/GENERIC-CDC.md>) | 汎用CDCのデータ経路、導入・保全・診断の境界と隔離Hostedの実測結果を確認する。 |
| [データ閲覧と管理画面を追加する](<operations/GUI.md>) | 運用者がGoldと公開世代を確認する画面を用意します。 |
| [運用、バックアップ、受入試験](<operations/OPERATIONS.md>) | 障害対応、状態の保全と合成データでの受入を行います。 |
| [工場テレメトリの接続と受入](<operations/TELEMETRY.md>) | 設備のMQTTを集め、Kafka経由の再送とGreptimeDBの時系列検索を検証します。 |
| [運用ポータルと追加ツール](<operations/TOOLS.md>) | OpenObserve、InfluxDBの設置と初回操作を確認します。 |
| [認証付きAPIとLangChain](<reference/API.md>) | 固定API操作とスナップショットを根拠にしたLangChain利用を確認します。 |
| [公式リファレンスと採用バージョン](<reference/REFERENCES.md>) | 固定した版と公式仕様への参照を調べます。 |
| [Foundation R CDC Infrastructure](<reviews/cdc-infrastructure.md>) | Kafka、Connect、実行イメージの検証と復旧の境界を整理する。 |
| [内包CDCの受入と配布物の復旧](<reviews/cdc-self-contained-acceptance.md>) | 連結試験、成果物の復元、WAN断、後続PRの合格条件を定める。 |
| [ADR: Foundation Rに閉じたCDC取り込みを追加する](<reviews/cdc-self-contained-adr.md>) | 内包CDCを任意構成として追加する理由、代案、取り消し条件を整理する。 |
| [Foundation R内包CDCの現状と設計差分](<reviews/cdc-self-contained-design.md>) | 現行の証拠と未実装範囲を区別し、追加する契約と配置を確認する。 |
| [内包CDCの権限境界と否定試験](<reviews/cdc-self-contained-threat-model.md>) | SQLとKafkaを主体別に許可し、異なる権限と入力を否定試験で検証する。 |
| [2026年12月3日 Foundation Rの更新記録](<reviews/updates-2026-12-03.md>) | 11月30日から12月3日までの変更、導入への影響、PRの扱いと検証根拠を追えるようにする。 |
| [2026年12月4日 Foundation Rの更新記録](<reviews/updates-2026-12-04.md>) | 文書の一括出力とCDC短期PoCの変更、検証結果、残っている受入を記録する。 |
| [アクセス行列: 通常利用・ローカル業務継続・緊急管理](<reviews/zero-trust-compose-access-matrix.md>) | アプリ別の認証、認可、ネットワーク、障害時の境界を定める。 |
| [ADR: ローカル優先と配備・アクセス境界の分離](<reviews/zero-trust-compose-adr.md>) | ローカル優先の設計選択、代案、および取り消せる条件を記録する。 |
| [Foundation Rのゼロトラスト・Compose・WAN断耐性の差分レビュー](<reviews/zero-trust-compose-gap-analysis.md>) | 追跡済み構成を棚卸しし、オンプレの自律運転を守る設計と段階的な受入条件を決める。 |
| [宣言台帳: Compose資源・イメージ・供給元](<reviews/zero-trust-compose-inventory.md>) | 追跡済みComposeの資源、上限と外部供給の前提を確認する。 |
| [脅威と受入試験の対応表](<reviews/zero-trust-compose-threat-test.md>) | 障害・認証・データ保全上の脅威から合格証拠までを追跡する。 |
| [WAN断の継続・容量・再送設計](<reviews/zero-trust-compose-wan-recovery.md>) | WAN断中のローカル処理、容量の仮定、復旧時の再送と検証を設計する。 |
| [CDC対象テーブルの設定と初期化](<setup/CDC-CONFIGURATION.md>) | CDC対象表、名前空間、環境別設定の保存先を決める。 |
| [オンプレとCloudflareをつなぐ](<setup/CLOUDFLARE.md>) | Cloudflare TunnelとAccessで承認済みGoldを読み取る経路を配備します。 |
| [Docker Composeと企業ネットワーク](<setup/COMPANY.md>) | Git・Docker・BuildKitの通信を準備し、配備先VMで直接起動します。 |
| [Compose配備モードの合成プラン](<setup/COMPOSE-MODES.md>) | 既存Composeを合成値だけで展開し、配備モードごとの差を確認する。 |
| [ファイル・SQL・Kafka・設備の入力契約](<setup/SOURCES.md>) | ファイル・SQLバッチ・Kafka・設備の入力契約を確認します。 |
| [Foundation Rの本運用をDocker Composeで始める](<setup/START.md>) | 本運用をDocker Composeで配備し、監視を確認して承認済みの入力を接続します。 |
| [会社VMの受入手順と合格条件](<testing/ACCEPTANCE.md>) | 導入後の検査を観測できる合格条件と照合します。 |
| [標準CDCのRawから隔離復元する](<testing/CDC-SHADOW.md>) | 汎用CDCの確定済みRawを、元環境から分離して照合する。 |
| [公式 DuckDB UI 2.0.1 の隔離 PoC（実験的）](<testing/DUCKDB-OFFICIAL-UI.md>) | 公式 DuckDB UI を合成データで試し、起動、公開範囲とライブ連携の制約を整理する。 |
| [日次生産Goldをmarimoで再現する](<../examples/marimo/README.md>) | 承認済みのGoldを別環境で確認し、工場別の日次生産と歩留まりを再集計します。 |
| [Rillで工場別の日次生産を探索する](<../examples/rill/README.md>) | 承認した日次生産Goldから、工場と期間を切り替えてKPIを確認します。 |
| [CDC Control DBの限定運用](<../infra/cdc_control/README.md>) | 専用PostgreSQL制御DBの権限分離、導入、診断、バックアップと復旧の手順を確認する。 |
| [Docker Composeで隔離PoCを試す](<../poc/README.md>) | 本運用と分けた環境を作り、合成入力・集計と診断画面を試します。 |

### 評価・報告担当

| 文書 | 目的 |
| --- | --- |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 |
| [構想と実装の対応](<architecture/ROADMAP.md>) | 設計上の目的と稼働する機能、評価候補を確認します。 |
| [基盤リソース監視とObservability比較PoC](<monitoring/OBSERVABILITY.md>) | 社内Linux VMをGrafanaとOpenObserveで監視し、隔離cgroupの指標と収集方式を比較する。 |
| [汎用CDCの構成・運用・隔離受入](<operations/GENERIC-CDC.md>) | 汎用CDCのデータ経路、導入・保全・診断の境界と隔離Hostedの実測結果を確認する。 |
| [説明スライド](<presentation/PRESENTATION.md>) | 概要、データの流れ、構成と配備を説明する資料です。 |
| [ネイティブ処理系の比較試験](<testing/EVALUATION.md>) | Sail、RisingWave、GreptimeDB、DataFusion、Ballista、Cometを合成データで起動・検証します。 |

### 運用担当

| 文書 | 目的 |
| --- | --- |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 |
| [承認済みGoldの送信待ち台帳（オフライン試作）](<architecture/GOLD-OUTBOX.md>) | 承認済み成果物のローカル保存、リモート確定とローカルACKの分離を確認する。 |
| [リポジトリのソフトウェア・スクリプト資産台帳](<architecture/REPOSITORY-SOFTWARE-CATALOG.md>) | 責務・由来・配備境界・未確認箇所を静的証跡からたどる。 |
| [基盤リソース監視とObservability比較PoC](<monitoring/OBSERVABILITY.md>) | 社内Linux VMをGrafanaとOpenObserveで監視し、隔離cgroupの指標と収集方式を比較する。 |
| [汎用CDCの構成・運用・隔離受入](<operations/GENERIC-CDC.md>) | 汎用CDCのデータ経路、導入・保全・診断の境界と隔離Hostedの実測結果を確認する。 |
| [工場のシフト暦で公開結果を照合する](<operations/SHIFT-REPORT.md>) | 公開世代のSilverを工場の現地シフト暦と照合し、実績・停止報告の根拠を保存します。 |
| [工場テレメトリの接続と受入](<operations/TELEMETRY.md>) | 設備のMQTTを集め、Kafka経由の再送とGreptimeDBの時系列検索を検証します。 |
| [運用ポータルと追加ツール](<operations/TOOLS.md>) | OpenObserve、InfluxDBの設置と初回操作を確認します。 |
| [Foundation R CDC Infrastructure](<reviews/cdc-infrastructure.md>) | Kafka、Connect、実行イメージの検証と復旧の境界を整理する。 |
| [内包CDCの受入と配布物の復旧](<reviews/cdc-self-contained-acceptance.md>) | 連結試験、成果物の復元、WAN断、後続PRの合格条件を定める。 |
| [ADR: Foundation Rに閉じたCDC取り込みを追加する](<reviews/cdc-self-contained-adr.md>) | 内包CDCを任意構成として追加する理由、代案、取り消し条件を整理する。 |
| [Foundation R内包CDCの現状と設計差分](<reviews/cdc-self-contained-design.md>) | 現行の証拠と未実装範囲を区別し、追加する契約と配置を確認する。 |
| [内包CDCの権限境界と否定試験](<reviews/cdc-self-contained-threat-model.md>) | SQLとKafkaを主体別に許可し、異なる権限と入力を否定試験で検証する。 |
| [2026年12月3日 Foundation Rの更新記録](<reviews/updates-2026-12-03.md>) | 11月30日から12月3日までの変更、導入への影響、PRの扱いと検証根拠を追えるようにする。 |
| [2026年12月4日 Foundation Rの更新記録](<reviews/updates-2026-12-04.md>) | 文書の一括出力とCDC短期PoCの変更、検証結果、残っている受入を記録する。 |
| [アクセス行列: 通常利用・ローカル業務継続・緊急管理](<reviews/zero-trust-compose-access-matrix.md>) | アプリ別の認証、認可、ネットワーク、障害時の境界を定める。 |
| [ADR: ローカル優先と配備・アクセス境界の分離](<reviews/zero-trust-compose-adr.md>) | ローカル優先の設計選択、代案、および取り消せる条件を記録する。 |
| [Foundation Rのゼロトラスト・Compose・WAN断耐性の差分レビュー](<reviews/zero-trust-compose-gap-analysis.md>) | 追跡済み構成を棚卸しし、オンプレの自律運転を守る設計と段階的な受入条件を決める。 |
| [宣言台帳: Compose資源・イメージ・供給元](<reviews/zero-trust-compose-inventory.md>) | 追跡済みComposeの資源、上限と外部供給の前提を確認する。 |
| [脅威と受入試験の対応表](<reviews/zero-trust-compose-threat-test.md>) | 障害・認証・データ保全上の脅威から合格証拠までを追跡する。 |
| [WAN断の継続・容量・再送設計](<reviews/zero-trust-compose-wan-recovery.md>) | WAN断中のローカル処理、容量の仮定、復旧時の再送と検証を設計する。 |
| [CDC対象テーブルの設定と初期化](<setup/CDC-CONFIGURATION.md>) | CDC対象表、名前空間、環境別設定の保存先を決める。 |
| [オンプレとCloudflareをつなぐ](<setup/CLOUDFLARE.md>) | Cloudflare TunnelとAccessで承認済みGoldを読み取る経路を配備します。 |
| [標準CDCのRawから隔離復元する](<testing/CDC-SHADOW.md>) | 汎用CDCの確定済みRawを、元環境から分離して照合する。 |
| [GitHub Actionsの検査一覧と使い方](<testing/CI.md>) | 変更内容から起動するワークフローを選び、PRの失敗箇所と再実行の条件を確認する。 |
| [CDC Control DBの限定運用](<../infra/cdc_control/README.md>) | 専用PostgreSQL制御DBの権限分離、導入、診断、バックアップと復旧の手順を確認する。 |

### 開発・設計担当

| 文書 | 目的 |
| --- | --- |
| [変更する人のための読みやすさと検証規約](<../CONTRIBUTING.md>) | 読みやすいコード・コメント・CLI説明と、専用uv環境での品質検査規約を揃える。 |
| [目的・読者から探す文書マニフェスト](<DOCUMENTATION-MANIFEST.md>) | 公開Markdown全件の固有の目的・読者・読む時点を、目的別と読者別に引く。 |
| [承認済みGoldの送信待ち台帳（オフライン試作）](<architecture/GOLD-OUTBOX.md>) | 承認済み成果物のローカル保存、リモート確定とローカルACKの分離を確認する。 |
| [リポジトリのソフトウェア・スクリプト資産台帳](<architecture/REPOSITORY-SOFTWARE-CATALOG.md>) | 責務・由来・配備境界・未確認箇所を静的証跡からたどる。 |
| [構想と実装の対応](<architecture/ROADMAP.md>) | 設計上の目的と稼働する機能、評価候補を確認します。 |
| [汎用CDCの構成・運用・隔離受入](<operations/GENERIC-CDC.md>) | 汎用CDCのデータ経路、導入・保全・診断の境界と隔離Hostedの実測結果を確認する。 |
| [Foundation R CDC Infrastructure](<reviews/cdc-infrastructure.md>) | Kafka、Connect、実行イメージの検証と復旧の境界を整理する。 |
| [内包CDCの受入と配布物の復旧](<reviews/cdc-self-contained-acceptance.md>) | 連結試験、成果物の復元、WAN断、後続PRの合格条件を定める。 |
| [ADR: Foundation Rに閉じたCDC取り込みを追加する](<reviews/cdc-self-contained-adr.md>) | 内包CDCを任意構成として追加する理由、代案、取り消し条件を整理する。 |
| [Foundation R内包CDCの現状と設計差分](<reviews/cdc-self-contained-design.md>) | 現行の証拠と未実装範囲を区別し、追加する契約と配置を確認する。 |
| [内包CDCの権限境界と否定試験](<reviews/cdc-self-contained-threat-model.md>) | SQLとKafkaを主体別に許可し、異なる権限と入力を否定試験で検証する。 |
| [2026年12月3日 Foundation Rの更新記録](<reviews/updates-2026-12-03.md>) | 11月30日から12月3日までの変更、導入への影響、PRの扱いと検証根拠を追えるようにする。 |
| [2026年12月4日 Foundation Rの更新記録](<reviews/updates-2026-12-04.md>) | 文書の一括出力とCDC短期PoCの変更、検証結果、残っている受入を記録する。 |
| [アクセス行列: 通常利用・ローカル業務継続・緊急管理](<reviews/zero-trust-compose-access-matrix.md>) | アプリ別の認証、認可、ネットワーク、障害時の境界を定める。 |
| [ADR: ローカル優先と配備・アクセス境界の分離](<reviews/zero-trust-compose-adr.md>) | ローカル優先の設計選択、代案、および取り消せる条件を記録する。 |
| [Foundation Rのゼロトラスト・Compose・WAN断耐性の差分レビュー](<reviews/zero-trust-compose-gap-analysis.md>) | 追跡済み構成を棚卸しし、オンプレの自律運転を守る設計と段階的な受入条件を決める。 |
| [宣言台帳: Compose資源・イメージ・供給元](<reviews/zero-trust-compose-inventory.md>) | 追跡済みComposeの資源、上限と外部供給の前提を確認する。 |
| [脅威と受入試験の対応表](<reviews/zero-trust-compose-threat-test.md>) | 障害・認証・データ保全上の脅威から合格証拠までを追跡する。 |
| [WAN断の継続・容量・再送設計](<reviews/zero-trust-compose-wan-recovery.md>) | WAN断中のローカル処理、容量の仮定、復旧時の再送と検証を設計する。 |
| [GitHub Actionsの検査一覧と使い方](<testing/CI.md>) | 変更内容から起動するワークフローを選び、PRの失敗箇所と再実行の条件を確認する。 |
| [ネイティブ処理系の比較試験](<testing/EVALUATION.md>) | Sail、RisingWave、GreptimeDB、DataFusion、Ballista、Cometを合成データで起動・検証します。 |
| [PostgreSQL: gosuのみ差し替える候補](<../infra/cdc-infrastructure/postgres-gosu/README.md>) | 公式PostgreSQLイメージの設定を残すgosu更新案と、採用前に必要な確認を整理する。 |

## 文書を追加・変更するとき

1. 本文の初H1と役割を決め、[JSON正本](documentation-manifest.json)に1項目を追加・更新します。
2. purpose・audience・when_to_useはその文書固有の説明にします。prerequisitesとnextには登録済みMarkdownの相対pathだけを指定します。
3. リポジトリの端末で `python3 tools/docs/documentation.py` を実行し、全目的欄と本一覧を生成します。マーカーの外側の本文は保持されます。
4. `python3 tools/docs/documentation.py --check` で登録・生成差分・ローカルリンク・見出しを検査します。外部URLの到達性は別確認です。
5. 図の生成キャプションは共通のpurpose_block APIを使います。本文生成器の出力とこの検査を両方確認します。

削除・改名時は相互参照と本文リンクも更新します。実環境の設定・証跡・記入済み報告書は登録せずGit外に保管します。
Gitのignore対象は列挙されません。既に追跡済みのファイルはignore設定だけでは対象外になりません。
削除・改名は `git rm` / `git mv`、または対象を確認した `git add -u` でindexにも反映してから生成します。追跡済みの未stage削除は欠落として検出されます。

## リンク検査の範囲と限界

inline/reference形式のMarkdownリンクと画像、HTMLのhref/src、見出しIDと明示id/nameを検査します。コードフェンス内の例は対象外です。参照先の存在、重複見出しの連番、repository外への逸脱を確認します。
外部URLへ通信しないため到達性は保証しません。独立した軽量検査であり、全CommonMark/GFM構文やGitHubの表示処理への完全適合を保証するものではありません。複雑な記法を追加した場合はGitHub上の表示とリンクも確認します。

記法の一次資料: [GFMのコードフェンス](https://github.github.com/gfm/#fenced-code-blocks)、[GitHubの見出しリンク](https://docs.github.com/en/get-started/writing-on-github/getting-started-with-writing-and-formatting-on-github/basic-writing-and-formatting-syntax#section-links)、[GitHubの相対リンク](https://docs.github.com/en/get-started/writing-on-github/getting-started-with-writing-and-formatting-on-github/basic-writing-and-formatting-syntax#relative-links)。
