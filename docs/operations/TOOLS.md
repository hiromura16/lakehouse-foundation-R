# 運用ポータルと追加ツール

<!-- doc-purpose:start -->
> **役割:** OpenObserve、InfluxDBの設置と初回操作を確認します。
>
> **対象読者:** 基盤構築担当 / 運用担当
>
> **読むタイミング:** 監視調査、設備時系列を追加するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [運用、バックアップ、受入試験](<OPERATIONS.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

[標準構成](../setup/START.md) の運用を始めた後、同じComposeプロジェクトに追加できます。管理画面は運用者向けです。会社VMではTLS終端またはSSH転送を用意し、Composeの公開ポートはループバックへ限定します。

| アプリ | 何に使うか | ホスト上の既定URL |
| --- | --- | --- |
| 運用ポータル | 疎通状況、作業別の入口、説明スライドを開く | `http://localhost:18506/` |
| OpenObserve | Rust製の観測基盤。取り込んだPrometheusの監視履歴をPromQLで調査 | `http://localhost:18508/` |
| InfluxDB 3 Explorer | 保存した測定点をSQLで検索し、表やチャートで確認 | `http://localhost:18509/` |
| InfluxDB 3 Core | Rust製の時系列DB。Line Protocolで受信し、DataFusionによるSQLを提供 | `http://localhost:18510`（API） |

InfluxDBの測定点は時系列の調査用データです。業務集計の公開範囲と版はIcebergのGoldで管理します。InfluxDB 3 Explorerには独自の利用条件があるため、会社で有効にする前に採用版の契約を確認します。[各コンポーネントの配布条件](../reference/REFERENCES.md#追加機能の配布条件) · [InfluxDB 3 Core](https://docs.influxdata.com/influxdb3/core/)

![現行の合成環境で撮影した運用ポータル](../native/images/operations-portal.png)

画像はn8n移管前の記録です。ポータルはLakekeeperとPrometheusの応答状態を表示します。両者の診断画面は [隔離PoC](../../poc/README.md) にあります。

ポータルで「応答なしだけ」を選ぶと、直前の確認で応答しなかったサービスに絞れます。
名前や用途で検索し、応答があるサービスを開いてメトリクスや集計を確認できます。
表示名と説明は [サービス一覧の設定](../../operations/portal/web/services.json) で管理します。
サービスの追加時は、同じ識別子の疎通ルートと公開用ポート設定も更新します。

## 既存のn8nを移管する前に

旧n8nが稼働している環境では、**Foundation Rを更新する前に**、切替時間と保全先を決めます。新しいComposeは既存のDBとボリュームを移管先へコピーしません。利用履歴や資格情報がある環境では、次の順に確認します。

1. Dokployの自動デプロイを使っている場合は切替まで一時停止します。Webhookの入口と新規のスケジュール実行を止め、公開中のフロー、実行中の処理、待機中の実行を記録します。実行中の処理を完了させ、待機中の実行を引き継ぐか終了するかを決めてから旧n8nを停止します。DBはバックアップが終わるまで参照できる状態にします。
2. 同じ停止点から専用PostgreSQL（旧 `tools-db`）の論理バックアップ、n8nのユーザーディレクトリ（旧 `tools-n8n`）、旧 `TOOLS_N8N_KEY` の実値、外部にある実行データ・カスタムノードを保全します。Compose、環境設定、Webhookの公開設定も変更前の版と関連付けます。バックアップと鍵は認可された別の保管先に置きます。CLIのワークフロー書き出しだけでは実行履歴や利用者、インスタンス設定を復元できません。
3. 移管先の別Composeプロジェクトに空のDBと空のボリュームを用意し、DBとユーザーディレクトリを復元します。移管先に運用中のデータがある場合は、その環境への上書きを避け、別環境で復元と統合方法を確認します。旧暗号鍵と同じ値を移管先の `N8N_ENCRYPTION_KEY` に設定します。復元した公開済みフローや待機中の実行が本番へ接続しないよう、入出力経路を隔離してから起動します。ログイン、資格情報での検証用接続、ワークフロー、履歴、合成Webhookの応答を確かめます。
4. 旧ネットワーク内の `http://lakehouse:8080` を参照するフローは、用途の権限に合う承認済みの接続先に切り替え、合成データで再試験します。Gold参照のフローは認証付き読取入口を使います。Webhook、OAuthコールバック、TLS終端を確認し、旧・新の片方だけが入力と定期実行を受ける状態で切り替えます。
5. 合格後にFoundation Rを更新します。切り戻しに備え、旧構成と旧ボリュームは保全期間中残します。切替に失敗した場合は、先に新側の入力とスケジュールを止め、切替後に新側で処理した内容を記録してから、旧構成と同じデータ・鍵・入口に戻します。旧ボリュームを削除する操作は保全と検証が済んでから別作業で行います。

[n8n公式の完全バックアップと復元](https://docs.n8n.io/deploy/host-n8n/keep-n8n-running/backup-and-restore) · [Webhook URLとリバースプロキシ](https://docs.n8n.io/deploy/host-n8n/configure-n8n/basic-configuration/configuration-examples/configure-webhook-urls-with-reverse-proxy)

## 起動する

配備先VMのPythonで追加ツールの秘密ファイルを初回だけ生成し、DokployまたはDocker Composeで配備します。閲覧を併用するときは [GUIの接続経路](GUI.md) を確認します。

**Bash / Zsh共通**

```bash
site="$HOME/.config/lakehouse-foundation-r/site.env"
tools="$HOME/.config/lakehouse-foundation-r/tools"
python3 setup/initialize_tools.py --directory "$tools"
```

Dokployでは `tools.env` の内容を同じComposeの **Environment** へ登録します。[会社VMの追加構成](../setup/COMPANY.md#追加のcompose構成を有効にする) に従い、**Run Command** に `-f deploy/operations/compose.tools.yaml` を追加してDeployを実行します。閲覧も使う場合は `-f deploy/operations/compose.gui.yaml` をその手前に置きます。初回にOpenObserveを設定するまでは転送用プロファイルを指定しません。

端末から直接Composeを起動する専用の検証環境では、`project` を同じプロジェクト名に統一します。検証の最初に `compose_files` へ実際に使う追加Composeファイルをすべて並べ、以後の例でも同じ配列を使います。閲覧やVM監視を使う場合は、それぞれ `-f deploy/operations/compose.gui.yaml` や `-f deploy/monitoring/compose.host-metrics.yaml` を加えます。

**Bash / Zsh共通**

```bash
project="lakehouse-r"
compose_files=(-f compose.yaml -f deploy/operations/compose.tools.yaml)
docker compose -p "$project" --env-file "$site" --env-file "$tools/tools.env" \
  "${compose_files[@]}" config --quiet
docker compose -p "$project" --env-file "$site" --env-file "$tools/tools.env" \
  "${compose_files[@]}" up -d --build --wait --wait-timeout 240
```

ポータルは `http://localhost:18506/`、Explorerは `http://localhost:18509/` です。PoCの入口は既定でループバックからそのまま開けます。OpenObserveは `tools.env` の `TOOLS_OBSERVE_USER` と `TOOLS_OBSERVE_PASSWORD` を使います。

ホストのポートは `TOOLS_PORT`、`TOOLS_OBSERVE_PORT`、`TOOLS_EXPLORER_PORT`、`TOOLS_INFLUX_PORT` で変更できます。OpenObserveの準備・検査とInfluxDBの合成入力のCLIには、変更後のポートを `--port` で渡します。ポータルの接続先URLは、開いているホスト名と構成で指定したポートを使います。[Dokployの配置手順](../setup/COMPANY.md)

## OpenObserveに監視メトリクスを送る

社内Linux VMのメトリクスを表示するときは、[ホストVM監視の手順](../monitoring/OBSERVABILITY.md#社内linux-vmをgrafanaとopenobserveで見る) で収集とダッシュボードを追加します。

初回は二段階です。まず `tools-metrics` を付けずにpreflightと標準
構成の起動を行い、OpenObserveがhealthyになるのを待ちます。
転送用パスコードはOpenObserveのAPI発行値だけを使います。任意の値を
作ったり、環境ファイルやチャットに転記したりしません。
`provision` はGit管理外のツール設定ディレクトリに
`observe-passcode` を0600で初回保存し、
[4パネルのダッシュボード](../../monitoring/openobserve/dashboards/applications.json)
を登録します。再実行しても既存ファイルや同名ボードを上書きしません。

`provision` と `verify` のCLIはホストの `127.0.0.1` に固定です。
OpenObserveを特定のLANアドレスだけにバインドするとCLIからは届きません。
初回設定と受信確認は既定のループバックで終えてから公開先を変更します。
継続してCLIを使う場合はループバックを維持します。別端末からは
SSH転送かアクセス制御済みのHTTPS経路を使います。
画面でボードを編集する前にJSONをエクスポートして保存します。

**Bash / Zsh共通**

```bash
python3 setup/preflight.py -p "$project" --env-file "$site" \
  --env-file "$tools/tools.env" "${compose_files[@]}"
docker compose -p "$project" --env-file "$site" --env-file "$tools/tools.env" \
  "${compose_files[@]}" up -d --build --wait --wait-timeout 240
python3 -m setup.configure_openobserve --directory "$tools" --port 18508
```

Dokployでは **Run Command** に `--profile tools-metrics` を `up` の前に追加し、同じComposeを再配備します。端末から直接起動した検証環境では、同じ `project`・環境ファイル・追加Composeファイルで転送を有効にします。

**Bash / Zsh共通**

```bash
docker compose -p "$project" --env-file "$site" --env-file "$tools/tools.env" \
  "${compose_files[@]}" --profile tools-metrics config --quiet
python3 setup/preflight.py -p "$project" --env-file "$site" \
  --env-file "$tools/tools.env" "${compose_files[@]}" \
  --profile tools-metrics
docker compose -p "$project" --env-file "$site" --env-file "$tools/tools.env" \
  "${compose_files[@]}" --profile tools-metrics up -d --wait
```

Dokployの **Docker → Containers** に表示される `observe-forwarder` が
healthyになると、転送用Agentの受付準備が完了しています。
OpenObserveへの到着は受信側で確認します。
[Prometheusのreadiness](https://prometheus.io/docs/prometheus/latest/management_api/#readiness-check)

1分ほど経ってからOpenObserveにログインし、**Dashboards → Foundation R 運用監視** を開きます。4パネルで、アプリ別の応答と所要時間、ジョブの成功件数、失敗件数を調べられます。

![OpenObserveの合成データ環境。アプリ別の応答・所要時間と、ジョブの成功・失敗の4パネル](../native/images/openobserve-runtime.png)

「サービスの応答」の1は期待したHTTP応答、0は疎通失敗です。同じアプリに複数の監視先がある場合は、失敗を見落とさないよう最小値を表示します。所要時間はアプリごとの最大値をミリ秒に換算します。凡例で表示するアプリを切り替えられます。系列がない場合は、画面の期間とRefresh、対象登録と転送を順に確認します。

**Bash / Zsh共通**

```bash
python3 -m operations.monitoring.verify_openobserve --directory "$tools" --port 18508
```

採取対象は [targets.yml](../../monitoring/tools-targets.yml) を編集します。Grafana側の編集は [監視設定](../monitoring/MONITORING.md) を参照してください。[Prometheus remote write](https://openobserve.ai/docs/ingestion/metrics/prometheus/) · [OpenObserveのインポート](https://openobserve.ai/docs/user-guide/analytics/dashboards/dashboards-in-openobserve/) · [OpenObserve 1.2.0の192列レイアウト](https://github.com/openobserve/openobserve/blob/v1.2.0/web/src/views/Dashboards/RenderDashboardCharts.vue#L1022-L1028)

OpenObserveを更新する前に、[バックアップと復元](OPERATIONS.md#バックアップと復元)に沿って、停止した状態で `tools-observe` ボリュームを保全してください。
1.1.2に切り戻す場合は、更新前のイメージとボリュームのバックアップを組み合わせて復元します。
標準設定では、旧版で読めないstaleness marker付きのメトリクスを生成しません。
運用ダッシュボードにはログインが必要です。公開リンク、合成監視、プロファイル受付は必要に応じて有効化できます。
[OpenObserve 1.2.0の更新時の注意点](https://github.com/openobserve/openobserve/releases/tag/v1.2.0#upgrade-notes)

## 設備の合成測定点を確認する

**Bash / Zsh共通**

```bash
python3 -m tests.integration.native.influx_check --token-file "$tools/influx-admin.json"
```

結果に `foundation_demo` と `points: 3` が表示されます。Explorerを初めて開くと利用条件の確認画面が表示されます。利用条件を読み、利用状況の送信設定を会社の方針に合わせて選んでください。設定画面の **Add Server** でDocker内部URL `http://influxdb3:8181` と `influx-admin.json` の `token` を登録します。データベース `foundation_demo` を選び、次のSQLで値を確認します。

```sql
SELECT time, device, celsius
FROM temperature
ORDER BY time DESC
LIMIT 3;
```

Explorerから同じCompose内のInfluxDB CoreやExplorer自身へつなぐときは、
HTTPプロキシを経由しません。Explorerだけで `NO_PROXY` と
`no_proxy` の既存値をそれぞれ保ち、`influxdb3,influx-explorer` を
追加します。未指定・空欄はどちらも
`localhost,127.0.0.1,::1` にこの2名を追加した値です。
公開ポート・接続トークンは変更しません。

Explorerはクエリモードで動かします。ここで使うInfluxDB Coreのトークンには管理権限があります。Explorerに到達できる利用者は登録済みトークンの権限で接続します。ループバックかアクセス制御済み経路で、接続登録と閲覧を許可された運用者に限定します。会社の設備データを送る前に、保持期間・バックアップとリストア・API認証を受け入れます。[InfluxDB Explorerの接続手順](https://docs.influxdata.com/influxdb3/explorer/get-started/) · [管理トークン](https://docs.influxdata.com/influxdb3/core/admin/tokens/)
