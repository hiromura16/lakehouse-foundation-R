# 認証付きAPIとLangChain

<!-- doc-purpose:start -->
> **役割:** 固定API操作とスナップショットを根拠にしたLangChain利用を確認します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** 分析やAIのツールを実装するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [アーキテクチャと業務契約](<../architecture/ARCHITECTURE.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

標準ではホストのloopbackで `http://127.0.0.1:18502` を待ち受けます。操作トークンと読取トークンは別々に生成されます。

| メソッドとパス | 認証 / 意味 |
| --- | --- |
| GET /openapi.json | OpenAPI 3.2.1の機械可読仕様。業務データを返しません。 |
| GET /health、GET /metrics | ヘルスと集計カウンタ。業務データを返しません。 |
| POST /run | WORKER_TOKEN。 `{"action":"medallion"}`、`ingest`、SQLバッチまたは大容量原本の保全を実行 |
| GET /v1/data-products | READER_TOKEN。表の用途、粒度、確認先と指標の定義 |
| GET /v1/ingestion/status | READER_TOKEN。直近のファイル取込と標準経路の公開中世代の件数 |
| GET /v1/releases/latest | READER_TOKEN。標準ソースの最新公開世代とその表スナップショット |
| GET /v1/gold/{dataset} | READER_TOKEN。 `limit=1..200` と任意の `release=<ID>` |
| GET /v1/cdc/gold/{dataset}、GET /v1/sql/gold/{dataset} | READER_TOKEN。該当する任意ソースの公開済みGold |

隔離PoCのイメージは、固定合成入力の照合用に `{"action":"verify"}` を受け付けます。本運用のイメージは操作用トークンを付けてもHTTP 403（`SYNTHETIC_VERIFICATION_DISABLED`）を返します。[隔離PoC](../../poc/README.md)

Goldのデータセット名は `factory_daily_production`、`sales_fulfillment`、`sensor_latest`、`sensor_minute` です。センサーの2表は標準ファイル経路にあります。 `release_snapshot_id` と `snapshot_id` は64-bit IDを改変しないよう文字列で返します。
公開一覧の `inputs` と `outputs` に含まれる表スナップショットIDも文字列です。
スナップショットがまだない表は `null` です。金額などのDECIMALは文字列、日付時刻はISO形式です。 `total_rows` と `truncated` で参照件数の限界を確認できます。未公開は404、認証エラーは401、処理中の別操作は409です。

### 固定した世代から必要な行を読む

Goldの各読取操作は、指定された制限の前にIcebergへ絞り込みを渡します。
`factory_id` は日次生産と設備、`equipment_id` は設備、
`sales_order_id` は受注・出荷の完全一致です。IDは大文字・小文字を区別し、
1〜128文字の表示可能な文字列です。

日付は `YYYY-MM-DD` 形式です。`date_from` を含み、`date_to` より前が
対象です。日次生産では生産日、受注・出荷では受注日、設備では計測・集計の
UTC日付を使います。絞り込んだ場合は `filters` を返し、`total_rows` は
その条件の行数、`truncated` は表示上限で切ったかどうかです。
複数の集計を同じ世代で読むときは `release` と必要な条件を併用します。

Goldの参照では、固定世代のArrowをバッチ順にDuckDBへ渡し、全件数を
数えながらキー順の上限行を取得します。公開のスナップショットと
返却JSONの契約は共通です。1回の参照で処理する範囲は、絞り込み後の
10万行、Arrow 64 MiBを上限とします。超えた場合は503を返すため、工場、
設備、受注、日付などデータ製品が許可する条件で絞ります。
標準・CDC・SQLを合わせ、同時に開始できるGold参照は既定で2件です。枠が
埋まっている場合、認証と条件検査を通ったGold参照にはHTTP 503、
`GOLD_BUSY` と `Retry-After: 2` を返します。指定された秒数を待ってから
再試行してください。ヘルスとメトリクスは引き続き取得できます。
[PyIcebergのバッチ読取](https://py.iceberg.apache.org/reference/pyiceberg/table/#pyiceberg.table.DataScan.to_arrow_batch_reader)
· [DuckDBでのArrow入力](https://duckdb.org/docs/2.0/clients/python/data_ingestion)


### 取込状態と公開中のデータ

取込状態の `last_attempt` は、APIプロセス上で最後に受理された
`ingest` または `medallion` です。起動直後は `null` です。
`imported_files` は当該試行でBronzeの完了台帳に追加したファイル数です。
`received_deliveries` は同じ試行で新しく保存した受付票を、原本のみ
（`raw`）、正規化済み（`normalized`）、形式不備（`rejected`）で数えます。
取込が途中で失敗し、受付票の集計を返すところまで進まなかった場合は
`received_deliveries` に `null` が返ります。

業務が確定して設備だけに失敗した場合、ジョブはHTTP 200と `sensor` を返し、
取込状態の `last_attempt.status` は `partial` になります。
`sensor.status` が `retained` の場合、設備の4表は前回の正常版です。
`unavailable` は設備の初回確定前を示します。設備Goldを世代指定で読むと、
その世代の `sensor` と、計測結果を作った変換の `recipe` を取得できます。
運用では設備の `built_at` とエラー種別を確認します。

公開マニフェストに保存される `published` の件数は直近の成功世代です。
取込試行が失敗しても、公開世代は最後の成功時点に維持されます。
未公開の場合は `published` 自体が `null` になり、件数を保存する前に
公開された世代は `gold_rows` と `quarantine_rows` が `null` になります。

[API定義JSON](../../native/openapi.json) · [OpenAPI 3.2.1公式仕様](https://spec.openapis.org/oas/v3.2.1.html)

SQLバッチを反映するときのJSONは次の形です。[PostgreSQLのスナップショット](../setup/SOURCES.md#postgresqlの6表を同じ時点で取得する) と既定の固定SQLバッチで同じ操作を使います。抽出が返した `batch_id` と `observed_at` を指定してください。

```json
{"action":"sql-load","batch_id":"<抽出結果のSHA-256>","observed_at":"2026-01-05T12:00:00.0000000Z"}
```

対象Composeの `exec -T lakehouse` を使い、`job.json` に記録された内容IDと
観測時刻を指定します。CLIはコンテナ内にある操作トークンを使います。

**Bash / Zsh共通**

```bash
site="$HOME/.config/lakehouse-foundation-r/site.env"
project="lakehouse-r"
docker compose --env-file "$site" -p "$project" -f compose.yaml \
  exec -T lakehouse python -m native.api sql-load --batch-id "$batch_id" --observed-at "$observed_at"
```

大容量原本の保全は操作用トークンを使い、事前に専用受け渡し領域で確定した
ファイル名を指定します。内容はHTTPで送信しません。[原本の配置方法](../setup/SOURCES.md#大容量の原本を保全する)

```json
{"action":"archive","file":"inspection-0001.bin"}
```

## LangChainから参照する

Python 3.12以上とuvで、付属の例を専用virtualenvに入れます。既存例と同じhash付き依存セットを使います。APIの読取トークンはツールの実行環境だけに渡します。

**Bash / Zsh共通**

```bash
uv venv --python 3.12 "$HOME/.cache/lakehouse-r-ai"
uv pip sync --python "$HOME/.cache/lakehouse-r-ai/bin/python" \
  --require-hashes examples/ai/requirements.lock
```

ここで入力するのは `READER_TOKEN` です。

**Bash**

```bash
read -rs LAKEHOUSE_READER_TOKEN
export LAKEHOUSE_READER_TOKEN
export LAKEHOUSE_API_URL=http://127.0.0.1:18502
export LANGSMITH_TRACING=false
"$HOME/.cache/lakehouse-r-ai/bin/python" \
  examples/ai/native_tools.py factory_daily_production --limit 5
unset LAKEHOUSE_READER_TOKEN
```

[Pythonサンプル](../../examples/ai/native_tools.py) の `lakehouse_gold` を
LangChainのtoolsへ登録できます。最初の応答の `release_snapshot_id` を、同じ
`channel` の次の呼出しで `release` に渡すと、異なる表を同じ公開世代で比較できます。
結果を記述するときは、取込経路、表名、表スナップショット、公開世代を残します。
`truncated` が真なら、取得した行の範囲で解釈します。

LangChainとMCPの許可経路は、それぞれのプロセス環境の
`LAKEHOUSE_GOLD_CHANNELS` で管理します。既定は `files` のみです。
SQLも許可する場合は、呼出し前に環境変数を `files,sql` に設定し、
コマンドの引数に `--channel sql` を加えます。CDCには `cdc` を使います。

| `channel` | 選べる表 | 返却される表の接頭辞 |
| --- | --- | --- |
| `files`（既定） | 日次生産、受注・出荷、設備の最新値、設備の1分集計 | `gold.` |
| `sql` | 日次生産、受注・出荷 | `sql_gold.` |
| `cdc` | 日次生産、受注・出荷 | `cdc_gold.` |

各アダプターは、許可経路の固定GETだけを接続先へ送ります。返された表名、
指定した公開世代、スナップショットID、行数を応答の16 MiB上限とともに照合します。
APIへ直接接続する経路は、ネットワークと読取トークンの配布で管理します。
LangChainの `LAKEHOUSE_API_URL` はループバックHTTPまたはHTTPS originです。
モデル・トレーシング・社外送信の実行先は利用者が明示して構成します。

[LangChain公式 Tools](https://docs.langchain.com/oss/python/langchain/tools)


## ローカルMCPホストから参照する

MCPには2つの読取ツールがあります。

- `lakehouse_latest_release` は標準APIの `GET /v1/releases/latest` を使い、
  ファイル経路の一覧を返します。環境で `files` の参照を許可した場合に利用できます。
- `lakehouse_read_gold` の既定はファイル経路です。SQLとCDCでは、許可した
  `channel` を指定して最初のGold応答から `release_snapshot_id` を取得します。
  以降は同じ `channel` と `release` を指定して、その公開世代を照合します。

SQLを許可したMCPホストからの日次生産の読取引数は次の形です。

```json
{"dataset":"factory_daily_production","channel":"sql","limit":5}
```

Python 3.12とuvで、LangChainの環境と独立したMCP環境を作ります。

**Bash / Zsh共通**

```bash
uv venv --python 3.12 "$HOME/.cache/lakehouse-r-mcp"
uv pip sync --python "$HOME/.cache/lakehouse-r-mcp/bin/python" \
  --require-hashes --only-binary :all: examples/ai/requirements-mcp.lock
```

利用するMCPホストでローカル標準入出力のサーバーを追加します。
実行ファイルには上で作成した `bin/python` の絶対パス、引数には
[サーバースクリプト](../../examples/ai/mcp_server.py) の絶対パスを指定します。
MCPプロセスの環境に `LAKEHOUSE_READER_TOKEN` を秘密として渡します。
`LAKEHOUSE_API_URL` の初期値は `http://127.0.0.1:18502` です。
同じVM上から接続するか、別PCのホストで許可されたSSHトンネルを使い、
ローカルの接続ポートに合わせます。

MCPホスト自身が会話やツール結果をクラウドに送信する構成なら、
ホスト側の送信先と業務データの持出し許可を利用前に確認してください。
SQLやCDCを使う場合は、MCPプロセスの環境にも
`LAKEHOUSE_GOLD_CHANNELS` を設定します。アダプターはループバックHTTP上の
許可されたGold表を各回最大200行返します。また、ファイル経路の公開世代一覧を
読取権限で参照できます。

[Python MCP SDKのツール定義](https://py.sdk.modelcontextprotocol.io/servers/tools/) · [MCPのツール仕様](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)
