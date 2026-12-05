# Foundation Rの本運用をDocker Composeで始める

<!-- doc-purpose:start -->
> **役割:** 本運用をDocker Composeで配備し、監視を確認して承認済みの入力を接続します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** 初めて起動するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [Docker Composeと企業ネットワーク](<COMPANY.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## はじめて導入する人へ

Docker Composeは、アプリ、保存先、監視をまとめて起動するDockerのコマンドです。配備先のLinux VMに入り、GitHubから構成を取得してその場で起動します。利用者は起動後にブラウザーで集計や監視を確認できます。架空のデータを試す場合は [隔離PoC](../../poc/README.md) を開きます。

1. 管理者と、配備先VM、利用者が接続する経路、バックアップの保管先を確認します。
2. 構築担当者が非公開設定と入力の受け渡し先を用意し、Composeを起動します。
3. Grafanaで健康状態を確認してから、承認済みの入力を接続します。

## 1. 配備先を準備する

Linux x86-64、Docker Engine、Compose 2.23.1以上、Git、Python 3.12以上を用意します。標準構成を試すVMの初期目安は4 vCPU、8 GiB RAM、空き30 GiBです。Docker操作権限のある配備担当者が実行します。社内プロキシとCAは [企業ネットワーク](COMPANY.md) を参照してください。

既定の入口はIPv4ループバックです。Docker Engine 28.0未満では、同一L2からの到達を防ぐホスト側の設定も確認します。[Dockerのポート公開](https://docs.docker.com/engine/network/port-publishing/)

## 2. 初回の設定を作る

配備先VMの端末で、入力フォルダーを所有する一般ユーザーが実行します。

**Bash / Zsh共通**

```bash
git clone https://github.com/hiromura16/lakehouse-foundation-R.git &&
cd lakehouse-foundation-R &&
python3 setup/initialize_platform.py
```

非公開設定は `~/.config/lakehouse-foundation-r/site.env` に権限0600で保存されます。同じフォルダーの `landing/` が投入アプリとの受け渡し先です。場所は `setup/initialize_platform.py --help` にある `--output` と `--landing` で変更できます。既存環境では同じ資格情報と受け渡し先を使います。

## 3. 診断して起動する

以下の配備コマンドはcheckout直下で実行します。 `project` は稼働中のデータを識別する名前です。初回に選び、更新・停止・バックアップ・定期取込でも同じ名前を使います。追加構成がある場合は、[追加Composeと環境ファイル](COMPANY.md#追加のcompose構成を有効にする) に従い、すべての操作で同じ順序に揃えます。

**Bash / Zsh共通**

```bash
site="$HOME/.config/lakehouse-foundation-r/site.env"
project="lakehouse-r"
python3 setup/preflight.py --env-file "$site" -p "$project" -f compose.yaml &&
docker compose --env-file "$site" -p "$project" -f compose.yaml \
  up -d --build --wait --wait-timeout 180 &&
docker compose --env-file "$site" -p "$project" -f compose.yaml ps -a &&
docker compose --env-file "$site" -p "$project" -f compose.yaml \
  exec -T lakehouse python -m native.api health
```

`catalog-migrate` の終了コード0、常駐9サービスのhealthy、最後のコマンドの終了コード0を確認します。Grafanaは [許可されたSSH転送](../monitoring/MONITORING.md) から開きます。 [Composeの本運用ガイド](https://docs.docker.com/compose/how-tos/production/)

## 4. 業務データを接続する

[入力契約](SOURCES.md) に従って、原本の種類、投入元、公開対象と承認を揃え、投入アプリを本運用のlandingに接続します。初回の公開世代と件数を確認し、[定期取込とバックアップ](../operations/OPERATIONS.md) を設定します。合成データの演習は別のPoCプロジェクトで行います。

## 5. 更新と停止

更新前に稼働コミットと設定一式を記録し、[バックアップ](../operations/OPERATIONS.md#バックアップと復元) を確保します。 `git pull --ff-only` で承認済みの版を取得し、手順3を同じプロジェクト名と設定で実行します。ソースを指定タグで管理している場合は、承認したタグを別のcheckoutに展開してから同じ構成で起動します。既存のボリュームと入力先を維持するため、停止時は同じComposeの `stop` を使います。状態確認は `ps -a`、障害確認は `logs --tail 100 サービス名` です。

[企業ネットワーク](COMPANY.md) · [日常運用・復元](../operations/OPERATIONS.md) · [隔離PoC](../../poc/README.md)
