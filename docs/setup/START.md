# Foundation Rの本運用をDokployで始める

<!-- doc-purpose:start -->
> **役割:** 本運用をDokployで配備し、監視を確認して承認済みの入力を接続します。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** 初めて起動するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [Dokployと企業ネットワーク](<COMPANY.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

会社VMへの配備はDokployで行います。Docker ComposeはDokployがGitHubから取得して実行する構成ファイルです。初回の端末操作は、会社VMの通信確認、非公開設定の生成、配備の確認に使います。架空のデータから一通り試す場合は [隔離PoC](../../poc/README.md) を開きます。

## はじめて導入する人へ

Dokployは、GitHubにある構成を取得して、指定されたサーバーでアプリを起動する管理画面です。
構築を担当する人に「配備先VM」「Dokployで選ぶプロジェクト」「公開してよい接続先」の3点を
確認してください。使う人は、起動が終わったらブラウザーから公開済みの集計を確認できます。

1. 管理者と、どのVMに配備するかを決めます。
2. 構築担当者が一度だけ、接続に使う秘密とファイルの受け渡し先を作ります。
3. Dokployで起動し、監視画面で各サービスの状態を確認します。
4. 毎日の状態確認は [運用手順](../operations/OPERATIONS.md) と
   [運用ポータル](../operations/TOOLS.md) を使います。

## 構築担当者向け

以下のコマンドは、特記がある場合を除いてチェックアウト直下で実行します。
Dokployが使う設定の入口は `compose.yaml` です。追加Composeを使う場合はこの
ファイルを最初に指定し、その後に `deploy/` 配下の対象を指定します。
[Composeのファイル合成](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)

## 1. 配備先を確認する

- Linux x86-64の配備先にDocker Engine、Compose 2.23.1以上、Git、Python 3.12以上を用意します。標準構成を試すVMの初期目安は4 vCPU、8 GiB RAM、空き30 GiBです。
- この手順のホスト公開ポートはIPv4ループバックを使います。Docker Engine 28.0未満を使う場合は、同一L2からの到達を防ぐホスト側の設定を管理者と確認します。[Dockerのポート公開](https://docs.docker.com/engine/network/port-publishing/)
- Dokployの管理画面で、配備先のサーバーとプロジェクトを選べることを確認します。Docker Composeサービスを作成できる権限が必要です。
- 社内プロキシを使う場合は、VMのGit、DokployのGit取得、Docker EngineとBuildKitの経路を準備します。[プロキシ・CAの確認](COMPANY.md)

## 2. 配備先VMで非公開設定を作る

Dokployがコンテナを起動するVMにSSH接続し、ファイルの受け渡しを担当する一般ユーザーで実行します。ここでcloneするコピーは初回設定とDeploy前の診断に使います。Dokployは配備時に管理用のコピーを取得します。

**Bash / Zsh共通**

```bash
git clone https://github.com/hiromura16/lakehouse-foundation-R.git
cd lakehouse-foundation-R
python3 setup/initialize_platform.py
site="$HOME/.config/lakehouse-foundation-r/site.env"
landing="$HOME/.config/lakehouse-foundation-r/landing"
```

`site.env` は権限0600で生成されます。会社VMで安全に開き、次の手順で同じDokployサービスのEnvironmentへ内容を登録します。再配備でも同じ設定を使います。landingは入力の受け渡し先で、設定を生成したユーザーが書き込みます。

`setup/initialize_platform.py --help` では、秘密を書き出すファイルの指定
（`--output`）と、入力原本を受け渡すフォルダーの指定（`--landing`）を確認できます。
再配備では既存の設定を使い続けてください。新しい秘密を作ると、同じデータへ接続できなくなる
場合があります。

## 3. Dokployでサービスを作成する

1. **Projects** から対象プロジェクトと環境を開き、**Create Service → Compose** を選びます。**Compose Type** は **Docker Compose** にします。
2. **General** でProviderを **Git** にし、下表の値を設定して **Save** します。
3. **Environment** を開いて `site.env` の内容を登録します。**Create Environment File**（`.env` を作成） を有効にして **Save** します。プロジェクトと環境の共通設定に同じ名前がある場合は、対象サービスの値を確認します。企業CAやビルド用のプロキシが必要な場合は、[企業ネットワークの設定](COMPANY.md) もここで登録します。
4. 画面上部の **App Name** を控え、配備先VMで [Deploy前の診断](COMPANY.md#初回deployの前に配備先vmを診断する) を実行します。ファイル・ネットワーク・ポートの診断を、Deployと同じ設定で確認します。
5. **General → Deploy** を選び、**Deployments** の最新ログを開きます。初回はイメージと依存のダウンロードに時間がかかります。
6. **Docker → Containers** で対象サーバーを選びます。対象Composeの `catalog-migrate` は終了コード0、内部の `read-api` と `health-relay` を含む常駐9サービスはhealthyが合格です。Grafanaは標準で9対象を表示します。監視設定はGitの設定ファイルからイメージに組み込まれます。

| Generalの項目 | 入力する値 |
| --- | --- |
| Provider | Git |
| HTTPS URL（Repository URL） | `https://github.com/hiromura16/lakehouse-foundation-R.git` |
| Branch | `main` |
| Compose Path | `compose.yaml` |

[DokployのDocker Compose手順](https://docs.dokploy.com/docs/core/docker-compose) · [公開リポジトリのHTTPS設定](https://docs.dokploy.com/docs/core/providers)

## 4. 起動と監視を確認する

Dokployの **Docker → Containers** で `catalog-migrate` が終了コード0、常駐9サービスがhealthyであることを確認します。 `lakehouse` の **Terminal** で、次の読取専用の準備確認を実行できます。正常時は終了コード0です。

**Bash / Zsh共通**

```bash
python -m native.api health
```

別端末からは承認済みのSSH転送で [Grafana](http://localhost:18501/d/lakehouse-r-runtime) を開きます。標準の9対象の疎通と、配備したワーカーの状態を確認します。[GrafanaのログインとSSH転送](../monitoring/MONITORING.md)

## 5. 承認済みの入力を接続する

[外部入力の契約](SOURCES.md) を使い、取り込む原本の種類、投入元の権限、保管先、利用者に見せる集計を担当者と照合します。業務の承認後に、別の投入アプリを本運用のlandingへ接続します。初回の公開世代と件数を確認し、[定期取込](../operations/OPERATIONS.md#dokployで定期取込を実行する) と [バックアップ・復元](../operations/OPERATIONS.md#バックアップと復元) を設定します。

[業務集計画面](../operations/GUI.md)、[運用ポータル](../operations/TOOLS.md)、[社内VM監視](../monitoring/OBSERVABILITY.md) は、必要なものをDokployの同じComposeサービスに追加できます。[構成ごとの指定ファイルと合格条件](COMPANY.md#追加のcompose構成を有効にする)

## 6. 次回の配備

Dokployの同じComposeサービスで **Deploy** を実行します。停止や再開も同じサービスから操作します。設定生成は初回だけです。ログ、アプリの状態、公開世代を確認します。[運用・バックアップ](../operations/OPERATIONS.md)
