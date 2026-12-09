# ネイティブ処理系の比較試験

<!-- doc-purpose:start -->
> **役割:** Sail、RisingWave、GreptimeDB、DataFusion、Ballista、Cometを合成データで起動・検証します。
>
> **対象読者:** 開発・設計担当 / 評価・報告担当
>
> **読むタイミング:** ネイティブ製品を分けて実行し、結果を確認するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [構想と実装の対応](<../architecture/ROADMAP.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

比較試験は専用のDockerプロジェクトと合成入力だけで実施します。標準のCompose配備は [START](../setup/START.md) を、実際に提供する機能の範囲は [構想と実装の対応](../architecture/ROADMAP.md) を参照してください。

## CIの起動範囲

ネイティブ処理系の比較は、GitHub Actionsの
[ネイティブ処理系の合成データ比較](../../.github/workflows/evaluation.yml)
から手動で起動します。処理系、業務SQL、設備時系列の3種の比較は引き続き実行できます。
標準構成の自動受入とは分け、比較と標準の両方を毎回動かす必要はありません。

標準構成のワークフローは、独立CDC専用ファイルだけの変更では起動しません。
main向けのPR・pushは専用CDCの検証対象です。
main以外を対象とする同一リポジトリのPRではソース品質検査は残りますが、
独立CDCの実行試験は自動で起動しません。必要な場合は専用CDCを手動実行してください。
標準構成を手動実行したときは、業務契約ハッシュの照合も行います。

マルチパート原本保全の自動検証は標準のSeaweedFSを使います。
RustFS専用Composeだけの変更はRustFS専用検証で扱います。
原本保全でRustFSを指定して試す場合は、手動の `rustfs` または `all` を選びます。

| プロファイル | 構成 | 確認できる内容 |
| --- | --- | --- |
| `sail` | PySail 0.7.3、Spark Connectクライアント | 同じ8入力で再送、遅延、取消、型不正を処理 |
| `stream` | RisingWave 3.1.2、隔離Redpanda | Kafka上のDebezium形式の作成・訂正・削除から現在値を作成 |
| `timeseries` | GreptimeDB 1.3.1 | 3測定点の時系列SQLと最新値 |
| `distributed` | Ballista 55.0.0のScheduler・Executor | 別プロセスに登録し、共通の集計値を取得 |
| `accelerator` | Spark 4.2.1（Java 17）とComet 1.2.0 | 合計5,050とCometの物理実行プランを確認 |
| S3比較 | RustFS 1.0.7、Apache-2.0 | 隔離したLakekeeperからIcebergを公開し、認証・条件付き書込・再起動を確認 |
| 単体CLI | DataFusion 55.0.0 | 8入力の現在値、CSV・JSONLからParquetへの変換 |

配備するVMはプロファイルを一つずつ試せる空き容量を用意してください。接続先はループバックか専用ネットワークに限定します。CometはSparkとJVMを含むため、明示的に選んで動かす比較ジョブです。

## RustFSを別のS3保存先として試す

RustFS 1.0.7はRust製のS3互換ストレージです。専用ネットワークからS3を提供し、
APIやConsoleをホストへ公開しません。標準構成と同じLakekeeper・PyIceberg・DuckDB
を使い、新規のwarehouseと名前付きvolumeへ合成入力だけを保存します。
Linux amd64、Compose 2.24.4以上を使用します。
[公式Docker手順](https://docs.rustfs.com/en/installation/container/docker)
· [Composeファイルの上書き仕様](https://docs.docker.com/reference/compose-file/merge/#replace-value)

次のコマンドはcheckout直下から実行します。接続のある間にイメージを用意し、
内部専用ネットワークに切り替えてから起動します。必ずここで作る新しい
project名と設定を使ってください。既存のwarehouseへの上書きや移行には使用しません。

**Bash / Zsh共通**

```bash
stage=$(mktemp -d)
project="foundation-r-rustfs-$(openssl rand -hex 4)"
export RUSTFS_TEST_LAKEHOUSE_IMAGE="$project-lakehouse"
site="$stage/site.env"
landing="$stage/landing"
export FOUNDATION_R_POC_LANDING_DIR="$landing"
python3 setup/initialize_platform.py --output "$site" --landing "$landing"
docker compose --env-file "$site" -p "$project" \
  -f compose.yaml -f poc/compose.yaml -f tests/compose/compose.storage.rustfs.yaml build lakehouse
docker compose --env-file "$site" -p "$project" \
  -f compose.yaml -f poc/compose.yaml -f tests/compose/compose.storage.rustfs.yaml \
  pull storage catalog catalog-migrate catalog-db
docker compose --env-file "$site" -p "$project" \
  -f compose.yaml -f poc/compose.yaml -f tests/compose/compose.storage.rustfs.yaml \
  up -d --no-build --pull never --wait lakehouse
docker compose --env-file "$site" -p "$project" \
  -f compose.yaml -f poc/compose.yaml -f tests/compose/compose.storage.rustfs.yaml \
  exec -T lakehouse python - < tests/integration/native/rustfs_storage.py
docker compose --env-file "$site" -p "$project" \
  -f compose.yaml -f poc/compose.yaml -f tests/compose/compose.storage.rustfs.yaml \
  exec -T lakehouse python -m native.api verify
```

S3の匿名・誤認証は403、原本の条件付き書込の条件不一致は412。正常な条件のみ
更新を許可します。合成の受入11件に加え、6業務入力から得たGold14行とRaw6件の
SHA-256、Iceberg公開世代は、同じvolumeで再起動後も一致しました。
追加のCI受入では、上限ちょうど256 MiBの合成原本を操作API経由で保全します。
`If-None-Match` の衝突、誤ったSHA-256、不在と上限超過をそれぞれ照合します。
同じvolumeで再起動し、再送でS3オブジェクトとIceberg台帳の版を追加せず、
原本の保存長、SHA-256、台帳のスナップショットが一致することを確認します。
再起動前後の全バイトは各1 MiBずつ読み、保存時のメタデータと独立にSHA-256を
計算します。検証用には原本の着地と保存で各256 MiBの領域を使います。
[隔離受入の実行手順](../../.github/workflows/rustfs.yml) · [S3の条件付き作成・チェックサム](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html)

単一ノード、単一ディスクの試験です。企業利用ではIAM・TLS、監視、
複数ノードの障害復旧、データ移行を別の環境で確認します。
[公式S3互換性の範囲](https://docs.rustfs.com/en/reference/s3-compatibility)

検証を終了するだけなら同じファイル指定で `docker compose down` を実行します。
`down --volumes` は試験データも削除するため、証跡と保管の要否を確認してから実行します。

## 2 GiBの検査原本を両S3保存先で照合する

`LAKEHOUSE_ARCHIVE_MAX_MIB=2048` を指定した隔離環境で、同じ2 GiBの
合成原本を操作APIから受け付けました。両方で16 MiB×128パートを送り、
保存先の複合SHA-256と長さを確認してからIceberg台帳へ登録しました。
独立したS3の読取で全バイトのSHA-256を再計算し、ワーカーを正常停止・再起動
した後も同じ原本、Iceberg台帳のスナップショットID、SHA-256が一致しました。
再送応答の `object_created`、`registered` は両方falseでした。

| 保存先 | 初回のAPI完了 | 初回の全バイト読取りとSHA照合 | 再起動後の同じ入力でAPI完了 | 初回のワーカーcgroupメモリpeak |
| --- | --- | --- | --- | --- |
| SeaweedFS 4.53 | 31.6秒 | 7.6秒 | 4.9秒 | 約714 MiB |
| RustFS 1.0.6 | 54.4秒 | 5.4秒 | 3.9秒 | 約673 MiB |

Linux x86-64の同一ホスト上で、別プロジェクトを順に実行した単発試験です。
送信時間には原本のSHA照合、転送、保存後の確認と台帳登録を含みます。
cgroupの値はコンテナ全体のピークです。保存先の採否には、配備先での
ネットワーク、I/O、同時アクセス、保持容量、復元時間を追加で測ります。
通常の設定は256 MiB、公開CIでは257 MiBを両保存先で検証します。
[上限と再送の手順](../setup/SOURCES.md#大容量の原本を保全する)
· [257 MiBの隔離受入](../../.github/workflows/archive-multipart.yml)

### 原本転送の途中でワーカーを停止する

別のSeaweedFS 4.53試験では、512 MiBと1 GiBの合成原本の先頭16 MiBが
保存先に届いた時点で、ワーカーだけを強制終了しました。S3の本文はHEADと
GETで404、確定一覧とIceberg台帳に対象0件、検査前の台帳の版と一致しました。
[未完了一覧](../operations/OPERATIONS.md#保全先のマルチパート一覧を調べる) からは、キーや
upload IDを表示せずに中断1件を確認できました。

再起動後に同じ原本を送ると、512 MiBは32パートで約7.3秒、1 GiBは64パートで
約20.9秒で確定しました。保存した全バイトのSHA-256、複合SHA-256と台帳の
1件が一致し、追加の再送で世代は増えませんでした。隔離試験用の中断IDだけを
最後に取り除き、確定済み原本のSHAと台帳に影響がないことも確認しました。
会社VMでの処理時間は回線、ストレージ、並行負荷によって変わります。

## SailとDataFusionで同じ入力を照合する

Python 3.12とuvを使います。プロキシ環境ではuvが利用する経路にも会社のCAを設定します。SailのDockerビルドへ企業CAを渡す場合は `CORPORATE_CA_FILE` に配備先の絶対パスを設定します。

**Bash / Zsh共通**

```bash
uv venv --python 3.12 .venv-evaluation
uv pip sync --python .venv-evaluation/bin/python \
  --require-hashes evaluation/compute.lock
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile sail up -d --build --wait
.venv-evaluation/bin/python -m evaluation.compute sail
.venv-evaluation/bin/python -m evaluation.compute datafusion
```

同じSQLを初回1回、温まったセッションで3回実行します。P1の14.25を採用し、削除されたP2を除き、P3の型不正を報告します。DataFusionは別の合成入力をParquetにし、件数3と平均23.5を照合します。RSSはクライアントプロセス、時間はその実行に含まれるクエリを測っています。サーバーの起動時間や同一CPU制限の比較としては扱いません。[Sailの導入](https://github.com/lakehq/sail/blob/main/docs/introduction/getting-started/index.md) · [DataFusion PythonのI/O](https://datafusion.apache.org/python/user-guide/data-sources.html)

## DataFusionで業務20表の計算を照合する

RustのDataFusion 55.0.0で、既存の業務SQLからSilver 6表、Quarantine 6表、
Gold 2表を計算します。ローカルのSQLiteカタログで作った同じBronze 6表の
Iceberg V2スナップショットを固定し、標準DuckDB処理とDataFusion処理に
分けます。出力は別々のIceberg warehouseへ確定し、行、型、フィールドIDを
読戻して照合します。既存のエッジデータは期待値SQL 10件を両方で実行します。
追加データはUTC日付境界、マイクロ秒、原文のUnicodeと不正整数を含みます。
空のBronzeからも全14派生表のスキーマを照合します。

**Bash / Zsh共通**

```bash
uv venv --python 3.14 .venv-business-parity
uv pip sync --python .venv-business-parity/bin/python --require-hashes \
  --only-binary :all: native/requirements.lock \
  evaluation/parquet_benchmark.lock \
  evaluation/business_parity.lock
.venv-business-parity/bin/python -m evaluation.business_parity
```

既存の業務SQLへ適用した変換は、相関 `NOT EXISTS` を重複を除いた参照キーとの
左結合に置換、`count_if` をフィルター付き `count` へ置換、時刻の型を
UTCのマイクロ秒へ固定、JSONの原文を同じキー順で直列化、整数集計を
DECIMALへ広げてArrowで範囲を検査する処理です。DataFusion 55.0.0の
BIGINT集計は、上限を超えると符号が回り込むことを試験で確認します。

レガシー入力も別に照合します。計画日 `2024-11-01T00:00:00+09:00` を
DuckDBは11月1日、DataFusionは10月31日として扱います。DuckDBは
スラッシュ区切りの実績時刻と更新時刻を採用し、UTCの10月31日に良品11を
計上して製品の新版を選びます。DataFusionの直接実行では、その実績は
`invalid_timestamp` に隔離され、製品は旧版が選ばれます。指数表記の
単価 `1e6` はDuckDBで `1000000.00` となり、DataFusionでは受注が
`invalid_type`、参照先を失った出荷が `unknown_sales_order` になります。

同じレガシー入力で標準DuckDBが確定した型付きSilver 6表のスナップショットを
固定し、DataFusionでGold 2表だけを計算する評価も行います。別のIceberg
warehouseから読戻し、標準Goldと全行・型・IcebergフィールドIDが一致することを
検査します。標準構成はDuckDBで業務表を更新し、この比較処理は隔離した合成評価に
限定しています。
[DataFusionの設定](https://datafusion.apache.org/python/user-guide/configuration.html) · [実行プログラム](../../evaluation/business_parity.py)

### 型付きSilver 6表からGold 2表の計算時間を測る

同じ固定SilverをDuckDBとRustのDataFusionへ渡し、日次生産と
受注出荷の2表を計算します。合成データの受注数は200、2,000、8,000です。
各回の出力を、標準エンジンで先に確定したGoldの全行と正規化済みArrow型に
照合します。IcebergフィールドIDの一致は前述の別warehouseでの試験で確認します。

前節の `.venv-business-parity` を使い、利用可能な論理CPUが二つ以上ある
Linuxで実行します。 `--reverse` を指定するとDataFusionを先に測定します。
標準のComposeプロジェクトや保存先へ接続せず、合成データだけを作ります。

**Bash / Zsh共通**

```bash
.venv-business-parity/bin/python -m evaluation.typed_gold_benchmark --orders 200
.venv-business-parity/bin/python -m evaluation.typed_gold_benchmark --orders 2000 --reverse
.venv-business-parity/bin/python -m evaluation.typed_gold_benchmark --orders 8000
```

| 合成受注数 | Silver全行 | DuckDB 初回／反復中央値 | DataFusion 初回／反復中央値 |
| ---: | ---: | ---: | ---: |
| 200 | 1,404 | 15.97／15.65 ms | 25.34／14.83 ms |
| 2,000 | 14,004 | 16.98／14.34 ms | 27.56／16.65 ms |
| 8,000 | 56,004 | 31.70／22.70 ms | 101.32／21.40 ms |

Linux x86-64の同一ホストで論理CPUを二つに固定した今回の試験です。
同じセッションで、準備直後の1回と反復4回を測定しました。
`prepare_ms` はセッションと入力の準備、SQLの時間は計画から
2表をArrowへ返すまでです。入力・結果の検査やIcebergへの書込みは
計測区間の外です。今回の8,000受注では、初回と反復で両処理系の関係が
異なりました。採用判断には、入力分布、並列数、保持する表サイズ、
ファイルI/Oを運用環境で合わせます。
[計測コード](../../evaluation/typed_gold_benchmark.py)

## RisingWaveでKafkaの現在値を確認する

新規の合成試験プロジェクトで実行します。PostgreSQLクライアント `psql` が必要です。起動後に `psql` の接続が確立してからDDLを適用します。

**Bash / Zsh共通**

```bash
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile stream up -d
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml exec -T broker \
  rpk topic create foundation-r-evaluation-products --partitions 1
psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 18602 -U root -d dev \
  -f evaluation/stream.sql
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml exec -T broker \
  rpk topic produce foundation-r-evaluation-products \
  < evaluation/stream-events.jsonl
psql -X -h 127.0.0.1 -p 18602 -U root -d dev -Atc \
  'SELECT product_id, revision, cycle FROM evaluation_current ORDER BY product_id'
```

反映後の結果は `P1|20|14.25` です。標準CDCと同じ業務契約の全列照合、Icebergへの書き出しとその復旧は別の試験です。[RisingWaveのKafka構成](https://github.com/risingwavelabs/risingwave-docs/blob/main/integrations/sources/kafka.mdx)

## GreptimeDBの時系列を確認する

**Bash / Zsh共通**

```bash
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile timeseries up -d
python3 -m evaluation.greptime
```

合成3点で平均23.5、最新24.5を返します。InfluxDB側は [運用ツールの手順](../operations/TOOLS.md) で同じ測定値を確認できます。保持・再送・破損時復旧と負荷の比較は専用の連続試験で測ります。[GreptimeDBのスタンドアロン構成](https://docs.greptime.com/getting-started/installation/greptimedb-standalone/)

## 同じ24時間の設備データを2種類の時系列DBで比較する

計測当時のInfluxDB 3 Core 3.12.3とGreptimeDB 1.3.0へ、2設備の1分間隔の枠に
各2点、計5,760点の同じLine Protocolを送ります。2026年1月1日のUTC
24時間を固定し、範囲の終端は含めません。1分平均と件数の2,880行、
設備ごとの最新35.25・45.25、同じ入力の再送後も同じ結果に
なることを、Pythonで作った期待値と照合します。

初めて試す場合は、Composeファイルがあるcheckout直下で次を実行します。
2つの合成試験用プロジェクトを新たに作ります。ポートを他のプロジェクトが
使用中なら、`influx_port` と `greptime_port` の値を空いている番号に変えます。
会社の時系列DBや既存の運用ツールには書き込みません。

**Bash / Zsh共通**

```bash
stage=$(mktemp -d)
suffix=$(openssl rand -hex 4)
site="$stage/site.env"
tools="$stage/tools"
influx_port=18604
greptime_port=18603
python3 setup/initialize_platform.py --output "$site" --landing "$stage/landing"
python3 setup/initialize_tools.py --directory "$tools"
printf 'TOOLS_INFLUX_PORT=%s\nEVAL_GREPTIME_PORT=%s\n' \
  "$influx_port" "$greptime_port" > "$stage/ports.env"
influx=(docker compose -p "foundation-r-influx-$suffix" --env-file "$site"
  --env-file "$tools/tools.env" --env-file "$stage/ports.env"
  -f compose.yaml -f deploy/operations/compose.tools.yaml)
greptime=(docker compose -p "foundation-r-greptime-$suffix"
  --env-file "$stage/ports.env" --project-directory . -f tests/compose/compose.evaluation.yaml --profile timeseries)
"${influx[@]}" up -d --build --wait influxdb3
"${greptime[@]}" up -d greptime
curl --disable --fail --silent --noproxy '*' --retry-all-errors --retry 20 \
  --retry-delay 1 "http://127.0.0.1:$greptime_port/health"
compare=(python3 -m evaluation.timeseries_compare
  --database "foundation_eval_ts_$suffix" --influx-port "$influx_port"
  --greptime-port "$greptime_port" --token-file "$tools/influx-admin.json")
"${compare[@]}"
```

結果の `points` は5,760、`minute_groups` は2,880です。入力SHA-256は
`d85d289c1666db0bab3cc657ebb2669bf2b812e05d23f0f677b183173fa2a95c`、
時刻をUTCエポックのミリ秒に揃えた結果SHA-256は
`05e54197736a016a7f396fa4e8068066ced7089a06bc542e59d34751cb8cfe7f` です。
同じボリュームを停止後に起動したあと、同じ端末で
`"${compare[@]}" --verify-only` を実行すると書き込まずに照合します。

| Bakuの合成試験 | InfluxDB 3 Core | GreptimeDB |
| --- | ---: | ---: |
| 初回書込のHTTP完了 | 711.17 ms | 17.84 ms |
| 書込後、最初の1分集計 | 33.39 ms | 8.10 ms |
| 直後の同じSQLを3回実行 | 15.51 ms | 7.49 ms |
| 同じボリュームの再起動 | 2,880行とSHAが一致 | 2,880行とSHAが一致 |
| 正常停止時に空の別ボリュームへコピーして起動 | 2,880行とSHAが一致 | 2,880行とSHAが一致 |

同一ホストで各コンテナを1 CPU・1 GiBに制限し、DB名を変えて順に3回
実行した中央値です。SQLはHTTPの送受信、応答の解析と時刻変換を含み、初回の
書込直後に測ります。OSのキャッシュはそのままです。書込完了はそれぞれの
APIが応答した時点で計測しています。障害時の永続化保証や、最大負荷と物理I/Oを
この値から判断するには追加試験が必要です。別ボリュームの復元は両DBを正常停止し、
同じ固定イメージとInfluxDBのノードIDで検査しました。会社の運用には、
[InfluxDBのバックアップと復元](https://docs.influxdata.com/influxdb3/core/admin/backup-restore/) と
[GreptimeDBの論理エクスポートとインポート](https://docs.greptime.com/reference/command-lines/utilities/data/) を参照します。

試験だけを止めるときは `"${influx[@]}" down` と `"${greptime[@]}" down` を
使います。試験結果を保存し、ボリュームが不要と確認した場合は同じコマンドに
`--volumes` を追加します。[実行プログラム](../../evaluation/timeseries_compare.py)
· [同じボリュームで再起動するCI](../../.github/workflows/evaluation.yml)
· [InfluxDBの書込API](https://docs.influxdata.com/influxdb3/core/api/write-data/)
· [GreptimeDBのLine Protocol](https://docs.greptime.com/user-guide/ingest-data/for-iot/influxdb-line-protocol/)

### 1時間保持の読み取り差

別の試験DBに2時間前と5分前の2点を送りました。InfluxDB Coreで
DB作成時に保持を `1h` にすると、クエリは5分前の1点だけを返しました。
GreptimeDBで表に `ttl='1h'` を設定し、2点を同じ書込・フラッシュで
保存すると、`ADMIN compact_table` の実行直後も両方の点が読めました。
2点を別々に書いてその都度フラッシュした試験では、古い点は読めませんでした。
決めた時刻以降の結果が必要な業務クエリでは、SQLにも時刻条件を指定します。
期限切れが読めなくなったことと、物理ファイルの削除時点は別の検査です。

InfluxDB CoreはDBごとの保持を作成時に固定し、DBの最大数は5です。
GreptimeDBはテーブルのTTLを指定でき、未指定の表はDBの設定を継承します。
無期限を扱うときも両製品の書式に合わせます。InfluxDB Coreの `0d` は
すべての点が期限切れになり、GreptimeDBの `0d` は無期限です。
長期間の履歴を参照するSQLは、InfluxDB Coreの既定Parquetファイル数制限を
設置先で確認し、長期の基準記録はIcebergへ保存します。
[InfluxDBの保持](https://docs.influxdata.com/influxdb3/core/reference/internals/data-retention/)
· [InfluxDBのDB上限](https://docs.influxdata.com/influxdb3/core/admin/databases/create/#database-limit)
· [InfluxDBの検索範囲](https://docs.influxdata.com/influxdb3/core/reference/config-options/#query-file-limit)
· [GreptimeDBのTTL](https://docs.greptime.com/reference/sql/create/#create-a-table-with-ttl)
· [GreptimeDBのストレージと圧縮](https://docs.greptime.com/contributor-guide/datanode/storage-engine/)

## 分散SQLを確認する

**Bash / Zsh共通**

```bash
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile distributed up -d
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile distributed-check \
  run --rm --build ballista-check
```

クライアントがSchedulerにSQLを送信し、Executorを経由した合計10を返します。複数ホスト、途中停止、分散時の性能は別の受入試験です。[BallistaのDocker構成](https://datafusion.apache.org/ballista/user-guide/deployment/docker.html)

## SparkとCometの実行プランを確認する

**Bash / Zsh共通**

```bash
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile accelerator \
  run --rm --build comet
```

Parquetを読み、合計5,050と実行プランのComet演算子を確認します。ビルドでは固定したJARを取得するため、Maven Centralへの到達経路が必要です。[Cometのインストールと対応版](https://datafusion.apache.org/comet/user-guide/)

## RisingWaveの追記をIceberg V2に確定する

Kafkaの合成トピック、RisingWave、Lakekeeper、SeaweedFS、読取用
PyIcebergを、標準とは別のComposeプロジェクトに起動します。
RisingWave 3.1.2の `rest_rust` を使用し、カタログURIは
`http://catalog:8181/catalog` と指定します。採用版のRustクライアントは
この後ろにAPIパスを連結するため、末尾スラッシュは付けません。
S3の合成認証はRisingWaveのプロセスへ渡し、DDL本文から分けます。

**Bash / Zsh共通**

```bash
uv venv --python 3.14 "$HOME/.cache/lakehouse-r-iceberg-evaluation"
uv pip sync --python "$HOME/.cache/lakehouse-r-iceberg-evaluation/bin/python" \
  --require-hashes tests/integration/iceberg/requirements-runner.lock
"$HOME/.cache/lakehouse-r-iceberg-evaluation/bin/python" \
  tests/integration/iceberg/acceptance.py
```

Dockerをsudoで実行する環境では試験プログラムに `--sudo` を付けます。
試験は新規環境の作成、各段階の照合、当該ボリュームの片付けを自動で行います。

| 試験 | Bakuの合成環境で確認した結果 |
| --- | --- |
| 最初の3点とRisingWave再起動 | 一意ID 3件、再起動の前後で同じIceberg V2スナップショット |
| 再開後の2点 | 新しいスナップショットで5件。別コンテナのPyIcebergで発生元UTC時刻のマイクロ秒、計測種別、値を照合 |
| カタログ停止中に2点、RisingWave再起動とカタログ復帰 | RisingWaveの確定を待った後に再送。Icebergでは全7件、重複0。さらに再起動しても同じスナップショット |
| S3認証 | 誤った認証でHTTP 403、検証した6サービスのログに生成した認証値の混入なし |

この試験は単一ノードで追記する経路です。CDCの更新・削除や並行書込、
OIDCと権限、コミット応答だけが失われるケースは別受入です。
同じ業務IDを別のKafkaイベントとして送った場合は、業務の再送契約が必要です。
[RisingWaveのIceberg確定と再送](https://docs.risingwave.com/iceberg/deliver-to-iceberg) · [採用版のRust REST選択](https://github.com/risingwavelabs/risingwave/blob/v3.1.2/src/connector/src/connector_common/iceberg/mod.rs) · [受入プログラム](../../tests/integration/iceberg/acceptance.py)

## Kafkaの設備原本をIcebergへ保管する

同じ相互運用試験では、型付けした計測点とは別に、2区画の専用Kafka
トピックを読み、RisingWaveの `FORMAT PLAIN ENCODE BYTES` と
Iceberg V2へ追記するシンクを使用します。`fixture.telemetry_wire_v2` に
Kafkaの区画・位置・記録時刻・キー・本文を保存します。本文内の設備時刻は
原本バイトの一部として残り、Kafkaの時刻へ置き換わりません。

最初の3件にはLine Protocolに加えて非UTF-8、NUL、改行のある原本が
含まれます。別プロセスのPyIcebergでキーと本文を全バイト照合し、
RisingWaveを再起動して入力なしで同じスナップショットを維持した後、
別区画の1件を追加して全4件と配送位置が一致することを確認しました。

このSQLの用途は、非NULLの設備原本を隔離環境で追記する試験です。
トピックの再作成は別の原本系列として管理し、運用時はKafka保持期限に
達する前に区画・位置の照合を行います。CDCの削除、Kafkaヘッダーの保存、
長期の保持や高負荷、標準の設備Goldへの正規化は別のデータ契約です。
[再現用SQL](../../evaluation/telemetry-wire.sql)
· [RisingWaveのKafkaバイト列とメタデータ](https://docs.risingwave.com/ingestion/sources/kafka#extract-metadata-from-kafka-sources)
· [Icebergシンク](https://docs.risingwave.com/iceberg/deliver-to-iceberg)

## RisingWaveの更新・削除をIceberg V2で読む

追記試験と同じ隔離構成に、合成Debezium JSONのINSERT・UPDATE・DELETEを
送ります。RisingWave 3.1.2の `rest_rust` から同じwarehouseの2表へ
書き、同梱の読取コンテナとRisingWaveの外部Iceberg読取で全行を照合します。
Lakekeeper 0.14.3、SeaweedFS 4.53、Redpanda 26.3.1のイメージと、
PyIceberg 0.12.0、DuckDB 2.0.1を固定しています。

| Iceberg V2へ書く方式 | 削除ファイル | 固定版での論理行の読取 |
| --- | --- | --- |
| 通常のMoR。`primary_key='id'`、`partition_by='bucket(4,id)'` | 等価削除。`content=2`、等価削除キーは`id`のIcebergフィールドID | DuckDBとRisingWave外部読取で一致。PyIcebergは初回INSERTを読めるが、等価削除を読取計画に含めるとエラー |
| PK-indexのMoR。`enable_pk_index='true'`、上流の主キーを使用、非パーティション表 | 位置削除。`content=1`。対象データファイルと行位置を指定 | PyIceberg、DuckDB、RisingWave外部読取で一致 |

PK-indexには `primary_key` を指定せず、上流の一意なキーを維持します。
両方に `SET sink_decouple=true` と `is_exactly_once='true'` を指定した
合成試験では、`rw_sink_decouple` の実効値は通常MoRが `true`、
PK-indexが `false` でした。公式文書が記載するsink decouplingを前提とした
exactly-onceの条件は、設定文字列だけでは確認できません。
[RisingWaveの配信設定](https://docs.risingwave.com/iceberg/deliver-to-iceberg) · [PK-indexのV2位置削除](https://github.com/risingwavelabs/risingwave/pull/26116) · [Iceberg仕様の削除適用](https://iceberg.apache.org/spec/#scan-planning) · [PyIcebergの読取計画](https://py.iceberg.apache.org/reference/pyiceberg/table/)

前節と同じ方法で仮想環境を作り、Linux amd64で次を実行します。
プロキシ経由の場合は事前に環境変数を設定します。実行ホストから
`extensions.duckdb.org` のHTTPSを許可してください。読取コンテナで
使う拡張は展開後のSHA-256とDuckDBの署名検証を使って固定します。

**Bash / Zsh共通**

```bash
"$HOME/.cache/lakehouse-r-iceberg-evaluation/bin/python" \
  tests/integration/iceberg/acceptance.py --upsert
```

Lakekeeper停止中に変更を送って接続失敗を観測し、RisingWaveを強制停止
します。カタログだけ復帰させると両表の現行世代と履歴は停止前のままです。
次に同じ永続ボリュームでRisingWaveを再開し、新しい世代で削除済みIDが
消え、残ったIDの数量と改訂番号が一致することを照合します。
試験の範囲は単一writer、Kafka 1区画、完全な更新前後の行、カタログに
到達できない故障です。コミット応答だけの消失と並行writerは別受入です。

固定イメージの隔離試験ではライセンスキーを渡さずにPK-indexが動作しました。
上流 `main` にはPK-indexの利用条件を変更する実装が入っており、更新時は
対象バージョンの配布・ライセンス条件を確認します。Copy-on-writeは
評価時に専用compactorがない環境で `ingestion` が進んでも `main` が
進まなかったため、標準設定に加えていません。
[ライセンス条件の上流変更](https://github.com/risingwavelabs/risingwave/pull/27970) · [compactorと書込方式](https://docs.risingwave.com/iceberg/write-modes) · [再現用プログラム](../../tests/integration/iceberg/upsert.py)

## 1万・10万・100万行のParquetを測る

DuckDB 2.0.1とDataFusion 55.0.0で、合成設備4列の同じParquetに対して
フィルター・設備×日集計・並べ替えを実行します。LinuxのCPU割当てを
同じ2つの論理CPUに固定し、各規模で実行順を入れ替えます。
各セッションは新しいプロセスの初回1回、同じセッションでの反復3回です。
測定中にOSページキャッシュを消していません。RSSはエンジン、Python、
Arrow、結果検証を含むプロセス全体の最大値です。

**Bash / Zsh共通**

```bash
uv venv --python 3.12 "$HOME/.cache/lakehouse-r-benchmark"
uv pip sync --python "$HOME/.cache/lakehouse-r-benchmark/bin/python" \
  --require-hashes evaluation/parquet_benchmark.lock
bench_result=$(mktemp -d)/parquet
"$HOME/.cache/lakehouse-r-benchmark/bin/python" \
  evaluation/parquet_benchmark.py --output "$bench_result" --threads 2
```

結果の `report.json` に入力ファイルの行数・サイズ・SHA-256、SQL、
出力スキーマ、独立集計の結果SHA-256、時間とRSSを記録します。
Intel Core i9-13900HのLinux x86_64環境で実施し、別ディレクトリへの
再生成を含めて96クエリで期待値に一致しました。

| 入力行 | 実Parquet合計 | DuckDBの初回／反復中央値（ms） | DataFusionの初回／反復中央値（ms） |
| ---: | ---: | ---: | ---: |
| 10,000 | 33,601 B | 8.11–118.59／8.06–14.00 | 8.77–19.10／5.09–10.64 |
| 100,000 | 286,964 B | 10.57–18.67／8.02–9.62 | 17.36–35.88／9.24–11.09 |
| 1,000,000 | 2,812,054 B | 27.96–30.37／18.60–18.85 | 45.04–47.92／20.55–26.70 |

100万行の初回計測では、最大RSSがDuckDB 99,528–100,824 KiB、
DataFusion 105,788–109,212 KiBでした。計測対象はローカルの列指向
フィルター集計です。少ない入力では初回のばらつきが大きく、エンジン選定時は
実際の列数、圧縮率、並列数、データ分布とネットワークを合わせて再測定します。
[2回の測定JSON](../../evaluation/parquet_benchmark_reference.json) · [Linuxの最大RSSの定義](https://man7.org/linux/man-pages/man2/getrusage.2.html) · [DataFusionの設定](https://datafusion.apache.org/python/user-guide/configuration.html)

## Gold読取のメモリと応答を照合する

BakuのローカルIcebergに合成95,000行、Parquet 25件を作り、固定した
公開世代から最大200行を参照しました。記録に日本語文字列、小数型と
NULLを含め、公開を更新せずに物理表へ追記した1行が応答へ混入しないことを
確認しました。全体、工場で絞った9,500行、該当なしの3パターンで、件数、
型、順序とレスポンスのSHA-256は前後で一致しています。

2論理CPU、PyIcebergの読取並列数2、各条件と実装を別プロセスで4回、
起動順を交互にして記録しました。OSページキャッシュは維持しています。
全体の中央値はArrow表を先に作る経路201.96 ms、バッチ読取175.06 ms。
プロセス最大RSSは約252〜277 MiBから約228〜237 MiBでした。工場で
絞った例のRSSには重なりがあり、測定値はネットワーク越しの性能や
同時アクセスの処理能力を示しません。
[PyIcebergの並列数](https://py.iceberg.apache.org/configuration/#concurrency)
· [DuckDBのArrowデータ取込](https://duckdb.org/docs/2.0/clients/python/data_ingestion)

## S3とカタログの更新を隔離で試す

Linux amd64の隔離環境で、SeaweedFS 4.53・Lakekeeper 0.14.3に
合成データと原本を保存しました。ワーカーを止めて同じS3ボリュームで
SeaweedFS 4.55を起動し、その後、同じPostgreSQLボリュームに対して
Lakekeeper 0.15.1の移行を実行しました。

| 照合 | 更新前、S3更新後、カタログ更新後の結果 |
| --- | --- |
| 日次生産Gold | 固定した公開世代、スナップショットIDと全14行が一致 |
| 257 MiBの原本 | 269,484,032バイトを全量読み、SHA-256、ETag、台帳のスナップショットが一致。元ファイルの再送は追加0 |
| 組み込み受入 | 各構成で11項目に成功 |
| 同じTrivyの脆弱性DBでのパッケージ照合 | SeaweedFSのHIGH 1件は4.55で0、LakekeeperのHIGH 1件は0.15.1で0 |

標準構成は更新後の2製品を使います。試験に用いたデータは合成です。
更新の作業順、バックアップと切り戻しの条件は
[運用手順](../operations/OPERATIONS.md#s3とカタログを更新する)で確認します。
[SeaweedFS 4.55](https://github.com/seaweedfs/seaweedfs/releases/tag/4.55)
· [Lakekeeper 0.15.1](https://github.com/lakekeeper/lakekeeper/releases/tag/v0.15.1)
· [保全と隔離復元](../operations/OPERATIONS.md#停止済みのdockerボリュームを採取する)

## 運用時に管理するサービスと保存先

表には、掲載した構成の常駐コンテナ数と、実際にサービスへマウントする
名前付きボリューム数を記載します。起動時だけの移行、検査クライアント、
会社側のlandingや秘密ファイルは数に含めません。短時間の検査でも、書き込む
結果の扱いと終了後に戻す対象を決めてから起動します。

| 構成 | 常駐 | 永続ボリューム | 戻す対象・採用時に検証すること |
| --- | ---: | ---: | --- |
| 標準のCompose | 9 | 4 | PostgreSQL、S3、Prometheus、Grafana。業務の復元ではカタログとS3を同じ停止時点から戻し、公開世代を照合 |
| 標準に閲覧と運用ツールを追加 | 15 | 7 | 標準の4個に、OpenObserve、InfluxDB、Explorerのボリュームを追加。転送を有効にする場合は常駐1を追加し、転送WALはtmpfsへ配置 |
| RustFSで標準の保存先を試す | 9 | 4 | 保存先1個を交換。試験は既存のS3ボリュームを共有せず、原本と表形式の互換を新規の倉庫で照合 |
| DuckDB・DataFusionの単体計測 | 0 | 0 | プロセス終了後に計測用ディレクトリを整理。入力と結果のハッシュ、計測設定を再現用に保存 |
| SailのSpark Connect試験 | 1 | 0 | Connectの版とSQLの対応範囲を固定し、同じ合成入力で再実行 |
| RisingWave＋隔離Kafkaの現在値試験 | 2 | 2 | ブローカーと現在値の位置を一致させる。Icebergへ書き出す場合は別構成のカタログとS3も管理 |
| InfluxDB 3 Core・GreptimeDBの単体比較 | 各1 | 各1 | 版、保持期間、書込と再起動、別ボリュームへの復元を個別に照合 |
| BallistaのScheduler・Executor | 2 | 0 | クエリの途中停止、複数ホスト、結果の再作成は採用条件 |
| Spark＋Cometのローカルジョブ | 0 | 0 | 一時ジョブのSpark本体、JVM、Cometの版を合わせ、対象SQLの実行プランを照合 |

各構成の対象はサービス定義から確認できます。運用で同じ名前付き
ボリュームに新しい版を適用する場合は、保全時の版と設定を復元先にも
用意し、対象の公開世代、取込位置と出力から必要なものを照合します。
[標準Compose](../../compose.yaml) · [評価用のCompose](../../tests/compose/compose.evaluation.yaml)
· [運用ツールのCompose](../../deploy/operations/compose.tools.yaml) · [復元手順](../operations/OPERATIONS.md)

## 試験の記録と停止

入力バイト数、行数、製品の版、実行ホスト、CPUとメモリ上限、初回・再実行の別、処理時間、出力の一致を同じ記録に残します。分散時は障害で失った作業の範囲と復旧までの操作も加えます。会社データの投入は [受入条件](ACCEPTANCE.md) に沿って設置先で行います。

**Bash / Zsh共通**

```bash
docker compose --project-directory . -f tests/compose/compose.evaluation.yaml --profile '*' down
```

この停止では永続volumeを保持します。
