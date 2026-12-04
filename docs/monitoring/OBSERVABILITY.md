# 基盤リソース監視とObservability比較PoC

<!-- doc-purpose:start -->
> **役割:** 社内Linux VMをGrafanaとOpenObserveで監視し、隔離cgroupの指標と収集方式を比較する。
>
> **対象読者:** 基盤構築担当 / 運用担当 / 評価・報告担当
>
> **読むタイミング:** 合成環境で監視を追加し、次の比較段階を計画するとき。
>
> **前提となる資料:** [Grafanaの稼働監視を設定ファイルで管理する](<MONITORING.md>)
>
> **次に読む資料:** [ネイティブ処理系の比較試験](<../testing/EVALUATION.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

Foundation Rでは、既存Prometheusが社内Linux VMや隔離PoCのメトリクスを集め、認証付きのGrafanaに表示します。OpenObserveの転送プロファイルを選ぶと、VM単位の集計をOpenObserveのダッシュボードでも調べられます。

## 社内Linux VMをGrafanaとOpenObserveで見る

```mermaid
flowchart LR
    V["社内Linux VMのNode Exporter"] -->|"管理ネットワークのmTLS"| P["Foundation R Prometheus"]
    P --> G["GrafanaのホストVM画面"]
    P -->|"VM単位の指標を転送"| O["OpenObserveのホストVM画面"]
```

監視するLinux VMごとにNode ExporterをOSのサービスとして起動します。Docker内の試験値とは別に、ホストOSから見えるCPU使用率、利用可能メモリから求めたメモリ使用率、対象のローカルファイルシステムで最も高いディスク使用率、ループバックを除く送受信を収集します。ネットワーク値はVMのインターフェイス全体の合計です。ブリッジと実NICの両方を含む環境では、合計が回線上の実転送量より多くなる場合があります。

### 監視されるVMの準備

1. VMのCPUに合う [Node Exporter v1.13.1の公式配布](https://github.com/prometheus/node_exporter/releases/tag/v1.13.1) を取得し、配布SHA-256を照合してから `node_exporter` を `/usr/local/bin/node_exporter` に配置します。
2. `node-exporter` の非ログイン用システムユーザーとグループを作ります。[systemdユニット](../../monitoring/hosts/lakehouse-node-exporter.service) を `/etc/systemd/system/lakehouse-node-exporter.service` へ配置します。
3. `/etc/lakehouse-node-exporter/` に [Web設定例](../../monitoring/hosts/host-exporter-web.example.yml) を `web.yml` として配置します。VMの管理用DNS名をSANに含む `server.pem`、対応する `server-key.pem`、Prometheusのクライアント証明書を発行した `client-ca.pem` を用意します。設定と鍵はrootと `node-exporter` グループが読めるようにし、秘密鍵は `0640` にします。クライアント用CAは監視専用に分離します。組織共用のCAを使う場合は `client_allowed_sans` に監視元証明書のSANを指定します。
4. 同じディレクトリの `listen.env` に `NODE_EXPORTER_LISTEN=<管理用IPv4>:9100` を書き、アドレスを実際の管理用インターフェースに置き換えます。VMのファイアウォールで、監視元として承認したホストからこのTCPポートへの経路だけを許可します。`systemctl daemon-reload`、`systemctl enable --now lakehouse-node-exporter` の順に実行します。

### Dokploy側の準備

1. DokployのDocker Engineから参照できるGit管理外のディレクトリを `HOST_METRICS_CONFIG_DIR` に指定します。[監視先の設定例](../../monitoring/hosts/host-targets.example.yml) を `targets.yml` として置きます。接続先には証明書のDNS名とポートを使い、`site` と `vm` は表示用の仮名です。半角英小文字・数字・ハイフンを使い、英小文字か数字で始めます。`site` は32文字以内、`vm` は64文字以内とし、組が重複しないようにします。
2. このディレクトリに、VMのサーバー証明書を発行した `ca.pem`、Prometheusの `client.pem` と `client-key.pem` を置きます。ディレクトリは `0750`、鍵と設定は `0640` を目安にし、Docker Engine上でPrometheusのコンテナUID 65534が読めるグループを設定します。ルートレスDockerではホスト側のマッピングも確認します。
3. Dokployの **Environment** に `HOST_METRICS_CONFIG_DIR` を登録します。[追加構成の配備手順](../setup/COMPANY.md#追加のcompose構成を有効にする) に従い、**Advanced → Run Command** の既存の指定に `-f deploy/monitoring/compose.host-metrics.yaml` を加えて `--build` 付きで配備します。収集は30秒間隔です。登録先は32件以内とし、上限を超えると取得は失敗します。監視先のファイル更新はPrometheusが検知します。CA、クライアント証明書や収集設定を入れ替えたときは再配備と疎通確認を行います。
4. Grafanaにログインし、**Foundation R ホストVM**（既定は `http://localhost:18501/d/lakehouse-r-host-vms`）を開きます。表示は [GrafanaのJSON](../../monitoring/hosts/host-vms.json)、計算と集計は [Prometheusのルール](../../monitoring/hosts/host-metrics-rules.yml) で管理します。
5. OpenObserveも使う場合は、運用ツールを起動して最初の `provision` でパスコードと [VMダッシュボードのJSON](../../monitoring/openobserve/dashboards/host-vms.json) を登録します。[転送設定](../operations/TOOLS.md#openobserveに監視メトリクスを送る) に従って `--profile tools-metrics` で再配備し、1分ほど待って `verify` を実行します。登録時は同名の既存ダッシュボードを保持します。

**Bash / Zsh共通**

```bash
python3 -m setup.configure_openobserve --directory "$tools" --host-metrics
# 上の転送設定に従ってtools-metricsを有効にしてから実行する。
python3 -m operations.monitoring.verify_openobserve --directory "$tools" --host-metrics
```

OpenObserveの設定を更新するときはダッシュボードから既存JSONをエクスポートし、変更したGit上のJSONを **Edit Dashboard JSON** で反映します。別名で試す場合は **Import → Custom** で追加します。[OpenObserveのダッシュボード管理](https://openobserve.ai/docs/user-guide/analytics/dashboards/manage-dashboards/)

Prometheusで `up{job="host-vm"}` を見ると接続を切り分けられます。`0` の場合はDNS、経路、VMの待受、CA、証明書のSANと期限を確認します。CPUとネットワークは複数の観測点が集まってから表示します。OpenObserveへ転送するのはVM・拠点の仮名と集計済み6系列です。

[Node Exporter公式ガイド](https://prometheus.io/docs/guides/node-exporter/) · [exporter-toolkitのTLS設定](https://github.com/prometheus/exporter-toolkit/blob/master/docs/web-configuration.md) · [Prometheusの設定](https://prometheus.io/docs/prometheus/latest/configuration/configuration/) · [OpenObserveのPrometheus取り込み](https://openobserve.ai/docs/ingestion/metrics/prometheus/)

## 段階1：VMとコンテナ相当のメトリクス

| 対象 | 役割と範囲 | 制限 |
| --- | --- | --- |
| Node Exporter | Docker内で見えるCPU・負荷・メモリ集計、コンテナ内のルートファイルシステムの空き、専用ネットワークの送受信 | ホストのディスク一覧やNIC、プロセスは収集しない。空きはコンテナから見たルートマウント値で、会社VMの使用量ではない |
| cAdvisor | 自身のprivate cgroupのCPU・メモリと、専用ネットワークの送受信・最終観測時刻 | 他のコンテナ、ホストのネットワークやDocker APIには接続しない |
| 既存Prometheus | 2取得先に15秒間隔で接続。指標、サンプル数とタイムアウトを制限 | 新規HTTP公開なし。保持15日／2GBの既存設定を変更しない |
| 既存Grafana | 「Foundation R 基盤リソース（検証用）」を既存のデータソースで表示 | 匿名アクセスを追加しない。未取得値をゼロと見なさない |

専用の内部ネットワークに参加するのは2つの収集サービスとPrometheusだけです。収集サービスはroot権限、ホストネットワーク、ホストのファイル、Dockerソケットを使いません。Dockerソケットの読み取り専用マウントはDocker APIへの強い権限を無くす手段ではないため使いません。実運用で複数コンテナの個別値を得る方式は別途、取得境界と権限を検証します。

固定版は [Node Exporter v1.13.1](https://github.com/prometheus/node_exporter/releases/tag/v1.13.1) と [cAdvisor v0.61.1](https://github.com/google/cadvisor/releases/tag/v0.61.1)（両方Apache-2.0、Linux amd64）です。参照は[Compose](../../tests/compose/compose.observability.yaml)でamd64マニフェストのdigestに固定しています。タグの更新時には公式レジストリのindex、プラットフォームのmanifest、configを区別して再確認し、同じ受入試験を再実行します。

### 使い方

Standardの非公開設定を持つ、隔離済みの合成環境だけで実行します。既存標準のポートや秘密の変更は不要です。`site` は合成環境用の非公開設定ファイルです。

**Bash / Zsh共通**

```bash
docker compose -p foundation-r-observability --env-file "$site" \
  -f compose.yaml -f tests/compose/compose.observability.yaml config --quiet
docker compose -p foundation-r-observability --env-file "$site" \
  -f compose.yaml -f tests/compose/compose.observability.yaml up -d --build \
  --wait prometheus grafana infra-node infra-cadvisor
```

既存Grafanaにログインし、UID `lakehouse-r-infrastructure` のダッシュボードを開きます。失敗した場合は先に `up{job=~"infra-vm|infra-container-fixture"}` を確認します。片付けは、合成環境専用プロジェクト名と同じCompose構成を指定します。比較のため一時停止するだけなら、永続ボリュームを削除しません。

**Bash / Zsh共通**

```bash
docker compose -p foundation-r-observability --env-file "$site" \
  -f compose.yaml -f tests/compose/compose.observability.yaml stop infra-node infra-cadvisor
```

GitHub CIは先に追加構成なしで標準の取得先が有効であることを確認し、その後に固有名の合成プロジェクトで2つの収集先を起動します。実行イメージ参照、ホストに開かないポート、閉域HTTP 200、Prometheusでの `UP`、Grafanaの認証・データソース・ダッシュボードをそれぞれ確認します。出力は固定ラベル、公開済みのイメージ参照、検査名だけで、実際の試料・ラベル値や認証情報は出しません。

| 合成環境で必須の実試料 | ファミリー（取得される指標の名前） |
| --- | --- |
| Node Exporter | `node_cpu_seconds_total`、`node_memory_MemAvailable_bytes`、`node_filesystem_avail_bytes`、`node_network_receive_bytes_total`、`node_network_transmit_bytes_total` |
| cAdvisor | `container_cpu_usage_seconds_total`、`container_memory_working_set_bytes`、`container_network_receive_bytes_total`、`container_network_transmit_bytes_total`、`container_last_seen` |

型宣言だけ、数値のない時系列、取得先が `UP` になっただけの状態は合格にしません。ホスト全体や他コンテナは `ci-environment-limited`（CI環境では未評価）であり、合成環境の合格は会社VMでの実測・受入を意味しません。検査後は同じ合成プロジェクトだけを削除します。会社環境への接続・配備は本PRに含みません。

## 次の比較は別PR

| 段階 | 固定した合成入力と評価 | 強み／要確認 |
| --- | --- | --- |
| 2：Loki、Quickwit、既存OpenObserve | 同じ時刻・レベル・IDの合成ログを投入し、同じ期間・一致件数で比較 | LokiはGrafanaとの連携、Quickwitは全文検索、OpenObserveは既存の統合UI。保持、障害後の再送、ディスク増加と日本語検索を測る |
| 3：Alloy、OpenTelemetry Collector | 同じ合成OTLPのmetric/log/traceを片方ずつ流し、再送と落とした件数を照合 | AlloyはGrafana系の設定統合、OpenTelemetry Collectorは標準OTLPに強い。二重転送、PRごとの依存増分、設定の運用負担を比較 |
| 4：収集負荷と復旧 | 同一Linux／CPU・RAM・保持と合成負荷で、空のボリュームから各構成を3回起動して比較 | 起動秒数、15秒間隔で10分のCPU・メモリ中央値/最大、ディスク増分、検索応答中央値/p95、停止中損失を記録 |

構成ごとの起動・停止・測定は同じ専用プロジェクトで行い、実機の負荷ではなく再現用の合成測定として報告します。CPU上限やRAM上限の設定値は計測値ではありません。段階2以降の部品、実測比較、外部転送はまだ実装・実測していません。ログ・トレースの外部SaaS送信はこのPoCの対象外です。
