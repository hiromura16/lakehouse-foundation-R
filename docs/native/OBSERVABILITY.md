# 基盤リソース監視とObservability比較PoC

<!-- doc-purpose:start -->
> **役割:** 既存認証を維持し、VMの可視指標と隔離cgroupの監視、ログと収集の比較方針を確認する。
>
> **対象読者:** 基盤構築担当 / 運用担当 / 評価・報告担当
>
> **読むタイミング:** 合成環境で監視を追加し、次の比較段階を計画するとき。
>
> **前提となる資料:** [Grafanaの稼働監視を設定ファイルで管理する](<MONITORING.md>)
>
> **次に読む資料:** [ネイティブ処理系の比較試験](<EVALUATION.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

Foundation Rの既存Prometheusが収集し、既存の認証付きGrafanaが表示します。追加構成を指定しない場合は、新規コンテナと取得先は作りません。Alertmanager、Blackbox、OpenObserveの認証・設定・ポートはこの段階では変更しません。

## 段階1：VMとコンテナ相当のメトリクス

| 対象 | 役割と範囲 | 制限 |
| --- | --- | --- |
| Node Exporter | Docker内で見えるVMのCPU、負荷、物理メモリの集計値 | ホストのディスク一覧、デバイス、プロセスを収集しない。実VM側の値との一致は配備先で別途確認 |
| cAdvisor | 自分に割り当てられたprivate cgroupのCPU・メモリ | Docker全体やコンテナ別の名前が見える構成ではない。ホスト側cgroupやDocker APIに接続しない |
| 既存Prometheus | 2取得先に15秒間隔で接続。指標、サンプル数とタイムアウトを制限 | 新規HTTP公開なし。保持15日／2GBの既存設定を変更しない |
| 既存Grafana | 「Foundation R 基盤リソース（検証用）」を既存のデータソースで表示 | 匿名アクセスを追加しない。未取得値をゼロと見なさない |

専用の内部ネットワークに参加するのは2つの収集サービスとPrometheusだけです。収集サービスはroot権限、ホストネットワーク、ホストのファイル、Dockerソケットを使いません。Dockerソケットの読み取り専用マウントはDocker APIへの強い権限を無くす手段ではないため使いません。実運用で複数コンテナの個別値を得る方式は別途、取得境界と権限を検証します。

固定版は [Node Exporter v1.13.1](https://github.com/prometheus/node_exporter/releases/tag/v1.13.1) と [cAdvisor v0.61.1](https://github.com/google/cadvisor/releases/tag/v0.61.1)（両方Apache-2.0、Linux amd64）です。参照は[Compose](../../compose.observability.yaml)でamd64マニフェストのdigestに固定しています。タグの更新時には公式レジストリのindex、プラットフォームのmanifest、configを区別して再確認し、同じ受入試験を再実行します。

### 使い方

Standardの非公開設定を持つ、隔離済みの合成環境だけで実行します。既存標準のポートや秘密の変更は不要です。`site` は合成環境用の非公開設定ファイルです。

**Bash / Zsh共通**

```bash
docker compose -p foundation-r-observability --env-file "$site" \
  -f compose.yaml -f compose.observability.yaml config --quiet
docker compose -p foundation-r-observability --env-file "$site" \
  -f compose.yaml -f compose.observability.yaml up -d --build \
  --wait prometheus grafana infra-node infra-cadvisor
```

既存Grafanaにログインし、UID `lakehouse-r-infrastructure` のダッシュボードを開きます。失敗した場合は先に `up{job=~"infra-vm|infra-container-fixture"}` を確認します。片付けは、合成環境専用プロジェクト名と同じCompose構成を指定します。比較のため一時停止するだけなら、永続ボリュームを削除しません。

**Bash / Zsh共通**

```bash
docker compose -p foundation-r-observability --env-file "$site" \
  -f compose.yaml -f compose.observability.yaml stop infra-node infra-cadvisor
```

GitHub CIは固有名の合成プロジェクトだけを起動し、標準との差分、両収集先の値とGrafana認証を検証します。検査後は同じ合成プロジェクトだけを削除します。会社環境での確認や配備は含みません。

## 次の比較は別PR

| 段階 | 固定した合成入力と評価 | 強み／要確認 |
| --- | --- | --- |
| 2：Loki、Quickwit、既存OpenObserve | 同じ時刻・レベル・IDの合成ログを投入し、同じ期間・一致件数で比較 | LokiはGrafanaとの連携、Quickwitは全文検索、OpenObserveは既存の統合UI。保持、障害後の再送、ディスク増加と日本語検索を測る |
| 3：Alloy、OpenTelemetry Collector | 同じ合成OTLPのmetric/log/traceを片方ずつ流し、再送と落とした件数を照合 | AlloyはGrafana系の設定統合、OpenTelemetry Collectorは標準OTLPに強い。二重転送、PRごとの依存増分、設定の運用負担を比較 |
| 4：収集負荷と復旧 | 同一Linux／CPU・RAM・保持と合成負荷で、空のボリュームから各構成を3回起動して比較 | 起動秒数、15秒間隔で10分のCPU・メモリ中央値/最大、ディスク増分、検索応答中央値/p95、停止中損失を記録 |

構成ごとの起動・停止・測定は同じ専用プロジェクトで行い、実機の負荷ではなく再現用の合成測定として報告します。CPU上限やRAM上限の設定値は計測値ではありません。段階2以降の部品、実測比較、外部転送はまだ実装・実測していません。ログ・トレースの外部SaaS送信はこのPoCの対象外です。
