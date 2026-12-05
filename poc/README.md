# Docker Composeで隔離PoCを試す

<!-- doc-purpose:start -->
> **役割:** 本運用と分けた環境を作り、合成入力・集計と診断画面を試します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** PoCで合成入力の取込や画面を最初に確認するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [会社VMの受入手順と合格条件](<../docs/testing/ACCEPTANCE.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../docs/DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## はじめて試す人へ

PoCは、架空の原本が取り込まれて集計・監視で見えるまでを試す環境です。PoC専用のComposeプロジェクトを作ります。会社の実データ、通常の接続先、運用の資格情報は持ち込まず、この手順で作ったファイルだけを使います。公開済みの結果はGrafanaや集計画面から見られます。本当に使う環境の配備は [本運用の初回導入](../docs/setup/START.md) を開きます。

| PoCで試すこと | 入口 |
| --- | --- |
| 合成データから日次集計まで | この文書の `poc/compose.yaml` と [合成入力の種類](../samples/README.md) |
| LakekeeperとPrometheusの診断画面 | `poc/compose.diagnostics.yaml`。既定は同じVMの18504と18505 |
| SQL Serverに固定の合成入力を書く | [書込前検査](#固定合成sqlの書込前検査) |
| 専用Kafka・Connectで自己署名SQL Serverに接続 | [CDC基盤のPoC TLS](../docs/reviews/cdc-infrastructure.md) |
| Kafkaのトピック・offset・lagを画面で見る | [Kafbat UIのPoC](../docs/testing/CDC-UI.md) |
| DuckDB UI、追加の処理エンジンと障害試験 | [DuckDB UI](../docs/testing/DUCKDB-OFFICIAL-UI.md) · [比較試験](../docs/testing/EVALUATION.md) · [CI](../docs/testing/CI.md) |

## 1. 専用の配置先を準備する

構築担当者は、PoC用VMか同等の隔離環境を選びます。同じVMに配備する場合は、Composeプロジェクト名、公開ポート、landing、資格情報、Composeプロジェクトのボリュームを本運用と別に割り当ててください。会社VMへの到達や取り込み先の確認は [企業ネットワーク](../docs/setup/COMPANY.md) に従います。

PoCを実行するVMのcheckout直下で、専用の非公開設定と空のlandingを作ります。

**Bash / Zsh共通**

```bash
poc_dir=$(mktemp -d "$HOME/foundation-r-poc.XXXXXXXX")
site="$poc_dir/site.env"
landing="$poc_dir/landing"
python3 setup/initialize_platform.py --output "$site" --landing "$landing"
printf "FOUNDATION_R_POC_LANDING_DIR='%s'\n" "$landing" >> "$site"
```

`FOUNDATION_R_POC_LANDING_DIR` は、合成入力だけを受ける専用の絶対パスです。生成済みの `LANDING_DIR` も同じ場所を指します。 `site.env` は認証情報を含み、設定を作成したユーザーにだけ読み書きを許可します。同じPoCを再開する場合は、ここで作成したファイルを再利用します。

## 2. 専用プロジェクトに配備する

PoC用の配備先のcheckout直下で実行します。同じVMに本運用がある場合は、起動前に `site.env` で公開ポートを別に割り当て、`LAKEHOUSE_BIND_IP` はループバックに設定します。

**Bash / Zsh共通**

```bash
project="lakehouse-r-poc"
poc_files=(-f compose.yaml -f poc/compose.yaml -f deploy/operations/compose.gui.yaml -f poc/compose.diagnostics.yaml)
python3 setup/preflight.py --env-file "$site" -p "$project" "${poc_files[@]}" &&
docker compose --env-file "$site" -p "$project" "${poc_files[@]}"   up -d --build --wait --wait-timeout 180
docker compose --env-file "$site" -p "$project" "${poc_files[@]}" ps -a
```

`catalog-migrate` の終了コード0と、常駐11サービスのhealthyを確認します。 `poc/compose.yaml` が合成検証イメージを選び、`poc/compose.diagnostics.yaml` が診断画面を追加します。合成ジョブだけを試すときは先頭の2ファイルを選びます。別端末からは許可されたSSH転送を使います。[Composeファイルの合成](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)

## 3. 合成入力と結果を照合する

手順2と同じ設定でPoCの検証を実行します。

**Bash / Zsh共通**

```bash
docker compose --env-file "$site" -p "$project" "${poc_files[@]}" \
  exec -T lakehouse python -m native.api verify
```

合格は `ok: true`、11項目、初回の取込7ファイル、再取込0ファイルです。これは一回の検査専用の名前空間を使います。

PoCのVMのcheckoutで、手順1で作った `landing` に合成入力を書き出します。

**Bash / Zsh共通**

```bash
python3 samples/generate-demo.py --output "$landing" \
  --seed 42 --orders 20 --days 7 --scenario edge
```

同じPoCプロジェクトで業務集計を発行します。

**Bash / Zsh共通**

```bash
docker compose --env-file "$site" -p "$project" "${poc_files[@]}" \
  exec -T lakehouse python -m native.api medallion
docker compose --env-file "$site" -p "$project" "${poc_files[@]}" \
  exec -T lakehouse python -m native.api gold factory_daily_production --limit 5
```

空のlandingからは `imported: 6`、`sql_statements: 14` になります。日次生産は2工場×7日の14行で、例のクエリは先頭5行を表示します。同じ入力を再処理すると新規0、`unchanged: true`、直前と同じ公開世代になります。

| 既定のホストURL | 確認する画面 |
| --- | --- |
| `http://127.0.0.1:18501/d/lakehouse-r-runtime` | Grafanaで監視対象とジョブ結果 |
| `http://127.0.0.1:18503/` | 取り込んで公開した合成データ |
| `http://127.0.0.1:18504/ui/` | 診断オーバーレイで追加したLakekeeper UI |
| `http://127.0.0.1:18505/targets` | 診断オーバーレイで追加したPrometheusの収集先 |

ポートを変更するときは `LAKEHOUSE_GRAFANA_PORT`、`LAKEHOUSE_API_PORT`、`LAKEHOUSE_BROWSER_PORT`、`LAKEHOUSE_CATALOG_PORT`、`LAKEHOUSE_PROMETHEUS_PORT` をPoCの非公開 `site.env`に登録します。Lakekeeperのポートを変えた場合はブラウザーから見た `LAKEHOUSE_CATALOG_URL` も併せて設定します。

[会社VMでの合否記録](../docs/testing/ACCEPTANCE.md)

Lakekeeperの診断入口は、閲覧と読み取り用の統計取得を受け付けます。名前空間やテーブルを変更する操作は入口で拒否します。画面の通信先は同じオリジンに制限されます。[Lakekeeperの管理API](https://docs.lakekeeper.io/docs/latest/api/management/)

## 固定合成SQLの書込前検査

固定合成SQLのDMLでは、設置情報と `lh_demo_writer` の所属、固定6表と実行記録に必要な実効権限、DBA設置済みの安全確認手続きの一致を確認します。管理対象外に実行できる書込・アクセス権限や、DB全体の強い権限があれば拒否します。別のオブジェクトやプリンシパルの名前がメタデータに見えるだけなら、データへのアクセス権があるとはみなしません。DBAの全件監査は別の厳格な検査です。

writerからCDCのキャプチャ情報を読めないときは `capture_instance` が `null` になることがあります。これはキャプチャの有無を断定せず、固定DMLにCDCの読取権限を付ける必要もありません。キャプチャの確認はCDC readerまたはDBAの権限で別に行ってください。

### 別のPoCとwriterを共有する場合（既定では無効）

通常は固定6表・実行記録以外のDML権限があれば拒否します。既存PoCと
ログインを分けられない場合に限り、DBAが別途審査して例外を登録できます。
[ポリシー表DDL](sqlserver/writer_legacy_policy.sql)と
[読取専用の委任確認手続き](sqlserver/writer_legacy_delegation.sql)は
自動実行しません。CLI、環境設定や画面から許可対象を追加する機能はありません。
別ログインで各用途を使える場合、この追加構成は不要です。

DBAは、dbo所有の既存制御スキーマで、対象インストールと現在のSQLログインに
対応するDBユーザーSIDとプリンシパルID、既存の通常表のオブジェクト・スキーマID、正確な名前、
表の作成日時、および事前承認した操作を1行ずつ登録します。対象は固定3スキーマ
以外の通常表で、操作は表全体への SELECT、INSERT、UPDATE、DELETE のいずれかです。
テンポラル表・メモリ最適化表・外部表には対応しません。
同じ表に表全体の権限があっても、別に明示した列の権限は許可しません。
列だけに付いたSELECTやUPDATE、許可対象外のSELECT、ビュー、シノニム、スキーマ全体の権限、
付与オプションや管理権限は例外にできません。上限は64行で、別ユーザー・別設置・
古い表の識別情報・重複・不明な権限があれば拒否します。

条件を満たす場合に限って、DBAは当該writerにポリシー表のSELECTと所定手続き
だけのEXECUTE・VIEW DEFINITIONを付与します。手続きはDBAの権限で委任可否を
確認し、安全か否かのみを返します。ポリシーを変更できる固定ロールや明示的な
DML・DDL権限が他の非DBAにある構成では使えません。DBAは導入前と権限変更時に
所有権チェーンや dbo の権限で動作する既存モジュールに、ポリシーを変更できる
経路がないことを別に確認します。本検査は任意モジュールの意味までは証明しません。
設定を解除する場合は、
DBAが既存PoCの付与を見直してから追加の読取・実行権限を取り消してください。
ポリシーなしに戻すだけでは、許可範囲外に残る実効DMLは拒否されます。

固定書込の対象・run ID・同意の条件は変わりません。例外表へのDMLをこの機能は
実行せず、通常の全件監査、読取元・制御用の検査も変更しません。

## PoCに限る残存リスクの扱い

この扱いは、使い捨ての検証環境と合成データで行うPoCだけが対象です。
本番配備の承認、脆弱性の解消、スキャン合格のいずれも意味しません。
検出は報告に残し、除外設定・終了コード・合格条件は変更しません。

- **PostgreSQLの一時例外は1件だけです。**
  `CVE-2025-68121` に対し、`postgres:18.7-alpine3.24` の
  固定イメージ索引
  `sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71`
  のLinux/amd64を、既存の隔離PoC構成で使う場合だけ対象とします。
  標準イメージ・物理復元の許可リストには手を加えません。
  上流イメージのgosuは起動時の権限切替に使われ、静的調査では
  TLS処理への呼出しを確認できませんでしたが、到達不能とは断定しません。
  DBのホスト向けポート公開、特権コンテナ、ホストソケットのマウントを
  許可せず、専用の内部ネットワークを維持します。外部入力を任意の
  引数・環境変数としてgosuに渡さない構成に限ります。条件が変わった
  場合は例外の対象外です。
- **再評価期限は2026-12-30です。**
  期限到来、または修正版を含む公式イメージが公開された時点の
  どちらか早い方で一時例外を終了します。再評価では固定digestの
  検査、初期化、既存ボリュームでの再起動、停止バックアップ、
  隔離復元・切り戻しを確認します。digest変更後は全27対象を
  再検査します。例外は自動延長しません。
- **InfluxDB 3 Explorerは既存の固定版を維持します。**
  `CVE-2023-45853` は報告に残します。Linux/amd64の固定索引
  `sha256:01a29e2e547574dbd112412af0ea81992f05457b0ce887d30453606b864d20e4`
  にはDebian Bookwormのzlibバイナリが入っています。
  [DebianのCVE台帳](https://security-tracker.debian.org/tracker/CVE-2023-45853)
  の表にはzlibが残っていますが、Bookwormの注記は該当する
  `contrib/minizip` がビルドされないため `ignored` としています。
  [別のソースパッケージminizip](https://security-tracker.debian.org/tracker/source-package/minizip)
  には修正版があり、zlibの判定とは区別します。
  同一イメージの棚卸しではMiniZipのパッケージ・実行ファイル・
  共有ライブラリが見つからず、起動スクリプトと実行ファイルの
  静的調査でも呼出しは確認できませんでした。これは稼働中の
  到達性を証明するものではありません。イメージ・実行モード・
  公開経路を変更する場合は再評価します。
