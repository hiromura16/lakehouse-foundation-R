# データ閲覧と管理画面を追加する

<!-- doc-purpose:start -->
> **役割:** 運用者がGoldと公開世代を確認する画面を用意します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** ブラウザーで実データと運用状態を確認するとき。
>
> **前提となる資料:** [Foundation Rの本運用をDokployで始める](<../setup/START.md>)
>
> **次に読む資料:** [Grafanaの稼働監視を設定ファイルで管理する](<../monitoring/MONITORING.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

`deploy/operations/compose.gui.yaml` を追加すると、運用者がGoldの公開済み結果をブラウザーで確認できます。入口はVMのループバックです。別端末からは承認済みのSSH転送または利用者を認証する同一ホストのHTTPS中継を使います。カタログとPrometheusの診断画面は [隔離PoC](../../poc/README.md) の追加構成で開きます。

| ホスト上の既定URL | 画面 | できること |
| --- | --- | --- |
| `http://localhost:18503/` | Streamlit | ファイル・SQL・CDCで公開した集計、公開世代ID、Icebergの表スナップショット |
| `http://localhost:18501/d/lakehouse-r-runtime` | Grafana | アプリの疎通、取得値、ジョブ結果のダッシュボード |
| `http://127.0.0.1:18502/health` | Lakehouse HTTP API | ワーカー状態。業務データのGETは読取トークンを要求 |

## 取り込み後に確認できること

投入と変換を終えたら、ブラウザーで対象行と数値が想定どおりかを確認します。**取込経路** の初期値は **ファイル** です。日次生産、受注・出荷、設備の最新値と1分集計を確認できます。例えば隔離PoCの合成データでは「日次生産」で2工場×7日、全14行を確認できます。

SQLバッチの反映結果は **SQL**、Kafka互換CDCの反映結果は **CDC** を選びます。この2経路では日次生産と受注・出荷を確認できます。

対象が多いときは、選んだ集計の **絞り込む** を開きます。
工場IDと設備IDは、画面に表示されるデータのIDを入力します。
受注・出荷では受注IDと受注日の条件が使えます。終了の境界日より前の
行が対象なので、例えば1月5日だけを調べる場合は開始日を1月5日、
終了の境界日を1月6日にします。
絞り込みを変えても、**最新版を読み込む** までは同じ公開世代を使います。

![ファイル・SQL・CDCを選ぶ欄と、合成データの工場F02の7日分を数値の定義と公開世代とともに表示した画面](../native/images/data-browser-demo.png)

同じブラウザーセッションでは、取込経路ごとに最初に開いた公開世代を保持します。絞り込みは取込経路と集計の組み合わせごとに保持します。**最新版を読み込む** を押すと、取得に成功した時点で選択した経路の公開世代を更新します。担当者に数値を問い合わせるときは、取込経路と「データの出所・公開世代」にある表名、公開世代ID、表のスナップショットIDを添えます。

| 確認する集計 | 確認の目安 |
| --- | --- |
| 日次生産 | 工場と生産日が揃っているか。計画数、良品数、不良数、停止時間が期待どおりか |
| 受注・出荷 | 出荷のない受注が残るか。未出荷数と遅延出荷数が想定と一致するか |
| 設備の最新値 | 測定値に続けて時刻と品質コードを確認。最新の値がBADの場合も表示される |
| 設備の1分集計 | 点数とGOODの点数を確認。平均・最小・最大はGOODのみを対象にする |

集計が見つからない場合は、選択中の経路の入力と変換が完了しているかを確認してください。公開後はその経路で **最新版を読み込む** を押します。照合時は表示行に加え、絞り込みに該当する総行数も確認します。[隔離PoC](../../poc/README.md) · [入出力契約](../setup/SOURCES.md)

## 起動と接続

1. [初回導入](../setup/START.md) に従って、checkout外に `site.env` と受け渡し先を作ります。
2. ブラウザーから使うホスト名が `localhost` と異なる場合は `LAKEHOUSE_BROWSER_HOST` を設定します。
3. 設定をDokployの **Environment** に登録します。[会社VMの追加構成](../setup/COMPANY.md#追加のcompose構成を有効にする) に従って、同じComposeサービスの **Run Command** に `-f deploy/operations/compose.gui.yaml` を追加し、再配備します。別端末では [SSHポート転送](../monitoring/MONITORING.md) またはアクセス制御済みのHTTPS経路を使います。

`site.env` の設定例です。TLSを終端する場合は、接続するブラウザーから見たホスト名とURLを入力します。

```dotenv
LAKEHOUSE_BROWSER_HOST=localhost
```

端末から直接Composeを起動する専用の検証環境では、起動時と同じプロジェクト名を`project` に設定して次を実行します。

**Bash / Zsh共通**

```bash
site="$HOME/.config/lakehouse-foundation-r/site.env"
project="lakehouse-r"
docker compose -p "$project" --env-file "$site" -f compose.yaml -f deploy/operations/compose.gui.yaml config --quiet
docker compose -p "$project" --env-file "$site" -f compose.yaml -f deploy/operations/compose.gui.yaml \
  up -d --build --wait --wait-timeout 180
```

### 運用画面の公開先と起動確認

| 既定のホストポート | 運用の入口 |
| --- | --- |
| 18501 | Grafana |
| 18502 | Lakehouse API |
| 18503 | Data Browser |
| 18506 | 運用ポータル |
| 18508 | OpenObserve |
| 18509 | InfluxDB 3 Explorer |
| 18510 | InfluxDB 3 Core API |

Data Browser、運用ポータル、Explorerはホストの `127.0.0.1` に限定します。旧設定の `LAKEHOUSE_POC_GUI_BIND_IP` は削除できます。別ホストから使う環境では、承認済みのSSH転送か、配備先VM上の利用者認証付きHTTPS中継へ切り替えます。 `LAKEHOUSE_BROWSER_HOST` は実際に利用者が開くホスト名を設定します。

起動時は `catalog-db` がhealthy、単発の `catalog-migrate` が終了コード0、`catalog` がhealthyであることを、同じプロジェクトとComposeファイルで `docker compose ps -a catalog-db catalog-migrate catalog` を使って確認します。監視結果やメトリクスはGrafanaから確認できます。[監視とダッシュボードの設定](../monitoring/MONITORING.md)

[Streamlit公式の表表示](https://docs.streamlit.io/develop/api-reference/data/st.dataframe)

## 計算を繰り返して確認する

同じGoldを別の担当者と調査するときは、承認済みの日次生産スナップショット
をmarimoに渡せます。工場ごとの日別グラフ・期間の歩留まりを確認でき、
入力SHA-256と公開世代を記録します。配備は専用プロジェクトで行い、
ブラウザー入口を認証で保護します。[Notebookの導入と合成データ](../../examples/marimo/README.md)

Rill DeveloperのPreviewでは、承認済みの日次生産を工場・期間で絞り、
YAMLで定義したKPIを確認します。日次計画の差や歩留まりの傾向を
ブラウザーで探索する合成の追加構成で、Rillの公式イメージを使用します。
[Rillで工場別KPIを探索する](../../examples/rill/README.md)
