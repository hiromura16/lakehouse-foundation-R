# データ閲覧と管理画面を追加する

<!-- doc-purpose:start -->
> **役割:** Gold・Lakekeeper・Prometheusの認証付き閲覧画面を用意します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** ブラウザーで実データと運用状態を確認するとき。
>
> **前提となる資料:** [Foundation Rの初回導入と操作](<START.md>)
>
> **次に読む資料:** [Grafanaの稼働監視を設定ファイルで管理する](<MONITORING.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

任意の `compose.gui.yaml` を重ねると、ブラウザーでGold、カタログ、監視の詳細を確認できます。閲覧ゲートウェイはNGINXです。3画面とも同じBasic認証を使います。Grafanaと読取APIはそれぞれの認証を使います。

| ホスト上の既定URL | 画面 | できること |
| --- | --- | --- |
| `http://localhost:18503/` | Streamlit | ファイル・SQL・CDCで公開した集計、公開世代ID、Icebergの表スナップショット |
| `http://localhost:18504/ui/` | Lakekeeper | 名前空間・テーブルとカタログ情報の閲覧。ゲートウェイでは更新要求を拒否 |
| `http://localhost:18505/targets` | Prometheus | 監視対象、プローブの結果、メトリクスとアラート |
| `http://localhost:18501/d/lakehouse-r-runtime` | Grafana | 稼働監視のダッシュボード |
| `http://127.0.0.1:18502/health` | Lakehouse HTTP API | ワーカー状態。業務データのGETは読取トークンを要求 |

## 取り込み後に確認できること

投入と変換を終えたら、ブラウザーで対象行と数値が想定どおりかを確認します。**取込経路** の初期値は **ファイル** です。日次生産、受注・出荷、設備の最新値と1分集計を確認できます。例えば初回導入の合成データでは「日次生産」で2工場×7日、全14行を確認できます。

SQLバッチの反映結果は **SQL**、Kafka互換CDCの反映結果は **CDC** を選びます。この2経路では日次生産と受注・出荷を確認できます。

対象が多いときは、選んだ集計の **絞り込む** を開きます。
工場IDと設備IDは、画面に表示されるデータのIDを入力します。
受注・出荷では受注IDと受注日の条件が使えます。終了の境界日より前の
行が対象なので、例えば1月5日だけを調べる場合は開始日を1月5日、
終了の境界日を1月6日にします。
絞り込みを変えても、**最新版を読み込む** までは同じ公開世代を使います。

![ファイル・SQL・CDCを選ぶ欄と、合成データの工場F02の7日分を数値の定義と公開世代とともに表示した画面](images/data-browser-demo.png)

同じブラウザーセッションでは、取込経路ごとに最初に開いた公開世代を保持します。絞り込みは取込経路と集計の組み合わせごとに保持します。**最新版を読み込む** を押すと、取得に成功した時点で選択した経路の公開世代を更新します。担当者に数値を問い合わせるときは、取込経路と「データの出所・公開世代」にある表名、公開世代ID、表のスナップショットIDを添えます。

| 確認する集計 | 確認の目安 |
| --- | --- |
| 日次生産 | 工場と生産日が揃っているか。計画数、良品数、不良数、停止時間が期待どおりか |
| 受注・出荷 | 出荷のない受注が残るか。未出荷数と遅延出荷数が想定と一致するか |
| 設備の最新値 | 測定値に続けて時刻と品質コードを確認。最新の値がBADの場合も表示される |
| 設備の1分集計 | 点数とGOODの点数を確認。平均・最小・最大はGOODのみを対象にする |

集計が見つからない場合は、選択中の経路の入力と変換が完了しているかを確認してください。公開後はその経路で **最新版を読み込む** を押します。照合時は表示行に加え、絞り込みに該当する総行数も確認します。[初回導入](START.md) · [入出力契約](SOURCES.md)

## DuckDBで日次生産を集計する

**日次生産**の下にある **DuckDBで日次生産を集計** を開きます。工場別の
生産量・歩留まり、または不良数・不良率を選び、工場ごとの最小生産日数を
指定します。歩留まり・不良率は元の各行の率を平均せず、それぞれ合計数量を
合計総生産数で割ります。総生産数が0の場合は未定義です。

対象は画面と同じ取込経路・公開世代・絞り込みです。APIの上限で対応する
全行が揃わなければ集計しません。表示上限を上げるか、日付や工場で対象を
絞ってください（最大200行）。生産日数はGold行が存在する日だけを数えます。

この機能はFoundation R独自の閲覧機能です。公式DuckDB UI拡張やMotherDuckは
使いません。既存の認証付き画面とGold読取APIを再利用し、それ以外の接続先や
ポート、認証は追加しません。メモリ内のDuckDBはファイル・ネットワーク・
拡張機能にアクセスせず、SQL入力やアップロードも受け付けません。

## 起動と接続

1. [初回導入](START.md) に従って、checkout外に `site.env` と受け渡し先を作ります。
2. 受け渡し先の所有ユーザーで、NGINXから読み取れる権限0600のBasic認証ファイルを作ります。OpenSSLを使う以下の例ではパスワードを画面に表示せず、SHA-512のcrypt形式で保存します。生成済みのファイルを維持したい場合は作成手順を再実行せず、同じファイルを使います。
3. `site.env` に `LAKEHOUSE_OPS_HTPASSWD` の絶対パスを設定します。ブラウザーから使うホスト名が `localhost` と異なる場合は `LAKEHOUSE_BROWSER_HOST`、Lakekeeperの接続先には `LAKEHOUSE_CATALOG_URL` を入力します。
4. Dokployの **Environment** に追加の3項目を登録します。[会社VMの追加構成](COMPANY.md#追加のcompose構成を有効にする) に従って、同じComposeサービスの **Run Command** に `-f compose.gui.yaml` を追加し、再配備します。別端末では [SSHポート転送](MONITORING.md) または許可済みのHTTPS経路を使います。

**Bash**

```bash
site="$HOME/.config/lakehouse-foundation-r/site.env"
auth="$HOME/.config/lakehouse-foundation-r/htpasswd"
(
  umask 077
  set -o noclobber
  read -rsp "閲覧用のパスワード: " viewer_password
  printf '\n'
  test -n "$viewer_password" || exit 1
  hash=$(printf '%s\n' "$viewer_password" | openssl passwd -6 -stdin) || exit 1
  printf 'operator:%s\n' "$hash" > "$auth"
)
```

`site.env` の設定例です。TLSを終端する場合は、接続するブラウザーから見たホスト名とURLを入力します。

```dotenv
LAKEHOUSE_OPS_HTPASSWD=/absolute/private/htpasswd
LAKEHOUSE_BROWSER_HOST=localhost
LAKEHOUSE_CATALOG_URL=http://localhost:18504
```

端末から直接Composeを起動する専用の検証環境では、起動時と同じプロジェクト名を`project` に設定して次を実行します。

**Bash / Zsh共通**

```bash
project="lakehouse-r"
docker compose -p "$project" --env-file "$site" -f compose.yaml -f compose.gui.yaml config --quiet
docker compose -p "$project" --env-file "$site" -f compose.yaml -f compose.gui.yaml \
  up -d --build --wait --wait-timeout 180
```

### 標準構成の公開先とLakekeeperの起動確認

公開ポートは既定でホストの `127.0.0.1` にだけバインドします。
`LAKEHOUSE_BIND_IP` を指定する場合はGit管理外の `site.env` に保存し、
同じファイルを `docker compose --env-file` と
`scripts/preflight.py --env-file` の両方に渡します。未指定・空欄は
既定に戻ります。シェル側の同名変数が環境ファイルを上書きするため、
設定変更時は重複指定を消し、起動前に `config --quiet` を確認します。

| 既定のホストポート | 既存の公開先 |
| --- | --- |
| 18501 | Grafana |
| 18502 | Lakehouse API |
| 18503 | Data Browser（閲覧プロキシ経由） |
| 18504 | Lakekeeper UI（閲覧プロキシ経由） |
| 18505 | Prometheus（閲覧プロキシ経由） |
| 18506 | 運用ポータル |
| 18507 | n8n（運用ポータルのプロキシ経由） |
| 18508 | OpenObserve |
| 18509 | InfluxDB 3 Explorer（運用ポータルのプロキシ経由） |
| 18510 | InfluxDB 3 Core API |

- **ローカル・SSH転送:** `LAKEHOUSE_BIND_IP=127.0.0.1` のまま使います。
- **別端末:** 特定のLAN側IPv4アドレスに限って開けられますが、10個の
  既存入口すべてに反映されます。許可済みの接続元をファイアウォール
  等で制限し、認証情報を平文HTTPで送らないでください。HTTPSを使う
  場合は許可したHTTPSプロキシでTLSを終端し、ComposeにはTLSを追加
  しません。同じホストでTLSを終端する場合はループバックを優先します。
  `0.0.0.0` は全IPv4インターフェース向けです。明示的なファイア
  ウォール制限がない環境では指定しないでください。
- **画面から見える名前:** `LAKEHOUSE_BROWSER_HOST` は画面が案内する
  ブラウザー向けホスト名です。実際にブラウザーで使う名前に揃えます。
  `LAKEHOUSE_CATALOG_URL` にはDocker内部名ではなく、ブラウザーから
  到達するLakekeeperの完全なURLを指定します。TLSを終端する場合の
  例は `https://catalog.example.test` です。公開先のバインドと画面に
  表示される接続名は別設定です。

起動確認では先に `catalog-db` がhealthy、次に単発の
`catalog-migrate` が終了コード0、最後に `catalog` がhealthyである
ことを確認します。同じプロジェクト・Composeの組み合わせで
`docker compose ps -a catalog-db catalog-migrate catalog` を使います。
ブラウザーの入口を変更しただけでは移行ジョブは不要になりません。
PostgreSQL、S3やバックエンドの新しいホスト向けポートは開けません。

標準の8個のwgetヘルスチェックは、コンテナ自身のループバックへの
通信だけプロキシを迂回します。既存のcurlや他の宛先の扱いは変更
しません。`examples/marimo` のComposeは標準構成のファイルや設定を
共有しない別例です。ただしDockerクライアントが全コンテナにプロキシ
変数を注入する環境では、その例のwgetも影響を受け得ます。今回その
例は変更していません。標準の隔離検証では、プロファイル込みの
常駐サービスがすべて起動し、定義済みのヘルスチェックがhealthyに
なることを確認します。Explorerには独自ヘルスチェックがないため、
コンテナの稼働と運用ポータル経由の成功応答を別々に確認します。

Lakekeeperには `LAKEHOUSE_CATALOG_URL` と同じホスト名・ポートから接続します。配置設定でポートを変更した場合は、ブラウザー向けURLも併せて更新します。Streamlitからは内部APIへ読取トークンだけを渡します。Lakekeeper UIがPOSTで要求するAPI統計は読取操作なので、ゲートウェイで該当パスだけ中継します。[Lakekeeper管理APIの仕様](https://docs.lakekeeper.io/docs/latest/api/management/)。S3、PostgreSQL、Blackboxの接続情報は [稼働監視](MONITORING.md) とCompose定義で管理します。

配布版Lakekeeper 0.15.1では、追加Composeでブラウザーのアンケートを
無効にします。カタログの閲覧ゲートは `connect-src 'self'` を返し、
テーブル一覧や統計の通信先を同じ公開元に制限します。更新通知の取得は
この入口の外部通信許可に含めません。カタログのIPが変わる更新後は、
`ops-proxy` を再起動して上流の名前を解決し直します。
[Lakekeeper 0.15.1の設定実装](https://raw.githubusercontent.com/lakekeeper/lakekeeper/v0.15.1/crates/lakekeeper-bin/src/ui.rs)
· [ブラウザー通信先の指定](https://developer.mozilla.org/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/connect-src)

[Streamlit公式の表表示](https://docs.streamlit.io/develop/api-reference/data/st.dataframe) · [NGINXのBasic認証](https://nginx.org/en/docs/http/ngx_http_auth_basic_module.html)


## 計算を繰り返して確認する

同じGoldを別の担当者と調査するときは、承認済みの日次生産スナップショット
をmarimoに渡せます。工場ごとの日別グラフ・期間の歩留まりを確認でき、
入力SHA-256と公開世代を記録します。配備は専用プロジェクトで行い、
ブラウザー入口を認証で保護します。[Notebookの導入と合成データ](../../examples/marimo/README.md)

Rill DeveloperのPreviewでは、承認済みの日次生産を工場・期間で絞り、
YAMLで定義したKPIを確認します。日次計画の差や歩留まりの傾向を
ブラウザーで探索する合成の追加構成で、Rillの公式イメージを使用します。
[Rillで工場別KPIを探索する](../../examples/rill/README.md)
