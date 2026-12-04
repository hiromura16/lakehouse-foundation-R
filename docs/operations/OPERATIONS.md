# 運用、バックアップ、受入試験

<!-- doc-purpose:start -->
> **役割:** 障害対応、状態の保全と合成データでの受入を行います。
>
> **対象読者:** 初めて使う人 / 基盤構築担当
>
> **読むタイミング:** 導入先で検証・運用するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** [会社VMの受入手順と合格条件](<../testing/ACCEPTANCE.md>) / [公式リファレンスと採用バージョン](<../reference/REFERENCES.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## 毎日の確認

1. Dokployの対象Composeと **Docker → Containers** で状態を確認し、Grafanaの監視先を確認します。標準9件、閲覧付き11件、運用ツール付き13件、両方付き15件です。[監視URLと接続方法](../monitoring/MONITORING.md)
2. `catalog-migrate` の終了コード0と、Lakehouseのhealthyを確認します。
3. 取り込み後は件数とGold公開世代を控えます。 `JOB_FAILED` のときは Dokployの対象コンテナの **View Logs** で例外型・行番号を確認し、完了印、列、空き領域、監視状態を照合します。
4. 入力修正後に同じジョブを再実行し、アプリが示す公開世代が更新されたことを確認します。古い世代を読む利用者がいる間は、そのIceberg表のスナップショットを失効させないでください。

| 症状 | 確認すること |
| --- | --- |
| GitHub cloneが403 | 同じHTTPS URLで `git ls-remote` を試し、会社のproxy・許可リストを確認。DokployでGitHub Appを使用している場合は連携対象も確認 |
| pull/buildがTLSエラー | ホスト、Docker daemon、BuildKitのどの層で失敗したか。 [企業設定](../setup/COMPANY.md) |
| bind mountのpermission denied | landing作成者と環境設定のUID/GID、ディレクトリ階層の権限、DokployのView Mounts。BuildKitで `fs.read` が出た場合は [CA・ミラーの事前ビルド](../setup/COMPANY.md#社内のpythonパッケージミラーを使う) を参照 |
| ポート競合、Dockerの割当プール枯渇 | [配備先VMの診断](../setup/COMPANY.md#初回deployの前に配備先vmを診断する) を同じApp Nameで実行し、`PORTS` または `IPV4_POOL` を確認 |
| 手元のブラウザーから画面を開けない | VMのIPv4ループバックとブラウザー側を分けて確認します。既定ポート・認証と、[SSH転送](../monitoring/MONITORING.md) または許可済みHTTPS経路を照合 |
| Grafanaが開けるがダッシュボードがない | provisioningのread権限とGrafanaログ。 [設定ファイル](../monitoring/MONITORING.md) |
| Goldが404 | `medallion` の成功、ファイル・SQL・CDCに合うAPIパス、指定世代の保持を確認。閲覧画面では「最新版を読み込む」で再確認 |
| 固定SQLのジョブが失敗 | 完了台帳、反映中の状態、公開中のGoldを端末から別々に照合。 [固定SQLの状態を確認する](#固定sqlの状態を確認する) |
| CDCが停止 | broker接続、保有topic、stateの所有者、保持期限がcheckpointを超えたか |

CLIで運用する場合は、Dokployに表示される実際の `appName` を `docker compose -p` に指定し、配備と同じComposeファイルおよび非公開設定を指定します。

## 固定SQLの状態を確認する

Dokployで対象Composeの `lakehouse` の **Terminal** を開いて実行します。
既存のカタログとオブジェクト保存先から運用状態を読み取ります。

**Bash / Zsh共通**

```bash
python -m native.sql_status
```

| 出力項目 | 確認できること |
| --- | --- |
| `last_completed` | 完了台帳で最新の観測。観測時刻、バッチID、反映ID、固定6表の選択・変更・現在件数、実行したSQL文数 |
| `apply` | 永続化された1行の反映状態。観測時刻、バッチID、反映ID、反映モード、`applying` または `idle` |
| `published` | 固定SQLのGoldの公開スナップショットID、公開時刻、公開表の件数 `gold_rows` |

固定SQLをまだ初期化していない場合は3項目とも `null` です。
計測結果が0件の場合は `0` を表示します。古い台帳や公開記録で計測して
いなかった件数は `null` です。接続先、ソース識別情報、業務行は出力しません。

三つの項目は別々の表を読み、それぞれ異なる時点の状態を示すことがあります。
例えばGoldの確定後に完了台帳の記録が失敗した場合は、`published` が新世代、
`apply.status` が `applying`、`last_completed` が直前の観測になります。
書込み処理の終了後に再度取得し、取込時の反映IDとログを照合します。
同じ原本と観測時刻で再実行する判断は、[固定SQLの再実行手順](../setup/SOURCES.md)に従います。

完了台帳の読取上限は100,000行です。上限超過や制御表の不整合は
`SQL_STATUS_INVALID`、接続・読取失敗は `SQL_STATUS_UNAVAILABLE` を
標準エラーに表示し、終了コード1を返します。

## Dokployで定期取込を実行する

配備先の管理画面で対象Composeの **Schedules** を開き、**Create
Schedule** を選びます。会社で使うDokployは修正済みの版を確認し、
試験時はv0.31.4の入力欄を基準にします。[Dokployの定期ジョブ](https://docs.dokploy.com/docs/core/schedule-jobs)
· [Dokploy v0.31.4](https://github.com/Dokploy/dokploy/releases/tag/v0.31.4)

| 入力欄 | 例 |
| --- | --- |
| **Service Name** | `lakehouse` |
| **Name** | `定期取込と業務集計` |
| **Cron Expression** | `7,22,37,52 * * * *` |
| **Timezone** | `Asia/Tokyo` |
| **Command** | `python -m native.api medallion --strict` |

最初に同じコマンドを `lakehouse` のTerminalで試します。**Run Manual
Schedule** で1回実行し、ジョブのログとGrafana、取込状態APIを照合します。
App Nameは配備時に決まるため、`COMPOSE_PROJECT_NAME` を別の名前へ
上書きすると対象コンテナを特定できなくなります。

正常完了と変更なしは終了0です。業務が公開され設備経路だけが更新保留に
なった場合は、結果JSONを出力して終了2を返します。別ジョブの実行中は
APIが409を返し、CLIは終了1になります。入力修正後に再実行します。
運用担当者は、投入側が完了印を確定する時刻と、実測した最長の処理時間を
基に実行間隔を選びます。トークンはコンテナの既存環境から渡され、Command
には書きません。[取込状態と認証](../reference/API.md#取込状態と公開中のデータ)

## 保全先のマルチパート一覧を調べる

容量を調査するときは、Dokployの `lakehouse` Terminalから、原本バケットの
予約prefix `archive/` に残るマルチパートを読み取れます。
一覧には現在送信中の要求も含まれます。

**Bash / Zsh共通**

```bash
python -m native.archive_uploads --before 2026-11-20 --max-pages 4
```

`before` はUTC午前0時です。その日時より前に開始した件数を
`initiated_before_cutoff` に、読んだ範囲の全件数を `uploads_seen` に返します。
1ページは最大250件、ページ上限は既定4、最大20です。
`has_next_page` が `true` の場合、件数と `inventory_sha256` は取得済みページの
範囲を表します。出力に個別のキーやupload IDは含みません。送信中の一覧は走査中に
変わるため、比較する場合は新規送信を止めてから読み直します。
[S3の一覧と2種類のマーカー](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListMultipartUploads.html) · [SeaweedFS 4.55の一覧実装](https://github.com/seaweedfs/seaweedfs/blob/4.55/weed/s3api/filer_multipart.go)

回収する場合は、対象バケットへの送信を行う全writerで新規受付を停止し、処理中の
要求が終了したことを確認します。単一PUTの終了は操作APIの応答と原本台帳で
確認します。承認済みの保守アカウントから対象の
バケット・キー・upload IDを照合し、放棄されたことを確認したIDのみ
`AbortMultipartUpload` で中断します。完了済みのオブジェクトは保全対象です。
中断後は権限を持つ管理者が `ListParts` または一覧を取り直して確認します。
標準のSeaweedFS構成でライフサイクルによる自動回収を採用する場合は、対象の
ルールと専用workerを隔離環境で動かし、期限到達後の回収まで受入します。
[S3のマルチパート中断](https://docs.aws.amazon.com/AmazonS3/latest/API/API_AbortMultipartUpload.html) · [SeaweedFSのライフサイクル運用](https://github.com/seaweedfs/seaweedfs/wiki/S3-Lifecycle-Operator-Guide)

## バックアップと復元

保全対象はカタログDB、S3のSeaweedFSデータと設定、landing原本、private `site.env` と暗号鍵、Grafana volumeと設定ファイル、必要に応じてPrometheusデータ、CDC SQLiteのディレクトリ全体とその運用設定です。追加構成ではOpenObserve、InfluxDB、Explorerのデータと資格情報も対象にします。DokployのVolume Backupsを使う場合、名前付きvolumeに加えてホストのlandingとCAを別途保全します。

1. 投入・変換・CDCを停止し、ジョブの完了を確認します。Dokployは対象のComposeだけをStopします。
   ワーカーはSIGTERMを受けると新規接続を止め、受付済みの要求が完了するのを待ちます。
   Composeの猶予は2分です。大きな原本や長い変換は先に完了を確認し、
   強制停止が発生した場合は公開世代と原本の台帳を照合してから再開します。
2. カタログとオブジェクトの同じ停止時点を、ホストのストレージスナップショットまたは運用で承認されたバックアップ手段で保全します。秘密は暗号化された保管先へ保存します。
3. 別VM・別projectに同時点の両方とprivate設定を復元します。会社側の実接続を作る前に、隔離状態で同じ公開世代とGold件数、S3原本hash、Grafana設定を照合します。
4. 更新の試験で問題が起きた場合は、採用版のGit commitとバックアップを揃えて隔離環境で復旧を検証します。DBのschema移行を行った後にコンテナタグだけ戻すと、DBが旧版に対応しない場合があります。

### PostgreSQL 18.7への更新

標準のcatalog-dbは、PostgreSQL 18.7の
Alpine 3.24版をダイジェストで固定します。18.6からの通常の更新は、
同じメジャー版のデータを使い、ダンプ・再ロードや `pg_upgrade` を
必要としません。PostgreSQLの公式リリースノートには、一部のGIN・GiST
およびTOASTなどに関わる索引破損の修正と、該当する索引を再構築する
条件が掲載されています。DBAと利用中の拡張・索引を確認します。
[PostgreSQL 18.7の移行とREINDEX](https://www.postgresql.org/docs/18/release-18-7.html)

1. 更新前に依存するアプリと定期書込みを停止し、カタログと保存先を
   同じ停止時点で保全します。採取時のCompose、固定イメージと台帳SHA-256を
   合わせて保持します。
2. 隔離した復元先で採取時の固定版を起動し、復元できることを確認します。
   同じ隔離先を18.7へ更新し、DBの照合プロバイダーと記録・実際の
   照合バージョン、Gold公開世代と原本のSHA-256を更新前後で照合します。
   バージョンが違う場合やリリースノートに該当する場合は、必要な索引を
   調べ、再構築を検証してから公開を再開します。
3. 本番では利用者へ停止時間を案内し、会社の手順を使って同じCompose
   プロジェクトとボリュームを更新します。DBとカタログのヘルス、
   運用ツールの読取、採取前と同じGold世代・原本を確認します。

2026-11-24にLinux amd64の固定イメージを比較した結果、旧版と新版とも
Alpine 3.24.4、musl 1.2.6-r3、ICU 78.1-r0、tzdata 2026f-r0でした。
修正版があるOSパッケージのHIGH検出は20件から1件に減り、残りは
libxml2のCVE-2026-86144です。gosuのGo 1.24.6由来の
CVE-2025-68121も両方で検出されました。このCVEはTLSセッション再開時の
特定の条件を対象にするため、バージョン検出と実行時の利用可否を分けて
評価します。
[PostgreSQLの公式イメージ](https://hub.docker.com/_/postgres)
· [Goの該当アドバイザリ](https://pkg.go.dev/vuln/GO-2026-4337)
· [隔離復元と更新のCI](../../.github/workflows/recovery.yml)

### S3とカタログを更新する

標準の保存先はSeaweedFS 4.55、カタログはLakekeeper 0.15.1です。
初回配置ではComposeの `catalog-migrate` が終了してからカタログが起動します。
既存の0.14.3と4.53を更新するときは、同じ保守時間にカタログと保存先を
停止して保全します。先に書込みと定期実行を止め、保全したイメージの組で
隔離復元を行い、固定Gold・原本・S3参照先を照合します。
[停止と保全の順序](../setup/COMPANY.md#停止する順序と保全の範囲)

1. データベースとストレージの空きを確認します。Lakekeeper 0.15の移行時は
   endpoint statisticsの表を複製するため、上流はその表の約2倍の空きを
   目安としています。移行と同時に `pg_dump` などの長いトランザクションが
   残らない時間を選び、カタログとデータベースの時刻を同期します。
2. 既存のApp Name、設定、名前付きボリュームで更新します。
   `catalog-migrate` の終了0、カタログとS3の応答、固定した公開世代・原本の
   一致を確認してから、定期実行や新規受付を戻します。
3. 切替前の版に戻す場合は、切替前に一緒に採取したカタログDBとS3を
   隔離の新規ボリュームへ復元し、元の固定イメージの組で起動します。
   `backup-native.py restore` が出力したComposeのイメージ指定を使います。
   古いアプリを移行後のデータベースで起動すると、旧版への切り戻しが
   成立しません。確認した復元先に利用者の接続を合わせます。

[Lakekeeper 0.15の移行条件](https://github.com/lakekeeper/lakekeeper/releases/tag/v0.15.0)
· [SeaweedFS 4.55の変更](https://github.com/seaweedfs/seaweedfs/releases/tag/4.55)
· [公開世代と原本を維持した更新試験](../testing/EVALUATION.md#s3とカタログの更新を隔離で試す)

### 停止済みのDockerボリュームを採取する

[保全コマンド](../../operations/backup/backup-native.py) は停止済みのFoundation Rと
追加サービスをDockerのプロジェクトラベルから見つけ、アタッチされていた
名前付き・匿名ボリュームを読み取り専用で採取します。PostgreSQL 18の
`pg_controldata` が正常停止を示すこと、稼働中のコンテナが同じvolumeを
使っていないことを先に確認します。収集中は他の管理者やAutoDeployに
起動されないよう運用を調整します。

例では標準構成の起動時と同じ `site` と `project` を使い、新規のバックアップ
出力をGit管理外に指定します。GUIなどを追加した配置では、停止時と再起動時に
配備時と同じComposeファイル・プロファイルをすべて指定してください。
出力先の親ディレクトリは所有者限定にし、保全に必要な空き容量を確認します。

**Bash / Zsh共通**

```bash
backup="$HOME/.config/lakehouse-foundation-r/backup-20261125"
docker compose --env-file "$site" -p "$project" stop
python3 operations/backup/backup-native.py capture --project "$project" "$backup"
python3 operations/backup/backup-native.py verify "$backup"
docker compose --env-file "$site" -p "$project" up -d --wait --wait-timeout 180
```

Dockerをsudoで利用する場合は採取コマンドに `--sudo` を付けます。
`capture` はサービスを停止・起動する操作を実行しません。エラーになった
採取先は `manifest.json` の有無を確認し、新しいディレクトリでやり直します。
`verify` は別のVMでも実行でき、配備元への接続が不要です。保全時の
`manifest_sha256` を別経路で保管しておくと、`--expected-manifest-sha256`
で台帳も照合できます。landing、CDCの `state`、非公開設定とCAは
配備先の管理領域から別に保全します。保全物は暗号化保管し、会社の
バックアップ権限と保持期間を適用してください。

[Docker公式のボリューム保全](https://docs.docker.com/engine/storage/volumes/#back-up-restore-or-migrate-data-volumes)
· [PostgreSQL 18のpg_controldata](https://www.postgresql.org/docs/18/app-pgcontroldata.html)

### 標準のDBと保存先を新しいボリュームへ復元する

`restore` は標準構成の `catalog-db` とSeaweedFSの `storage` を
空のローカルDockerボリュームへ展開します。対応する台帳は、固定イメージ3種とCPUを含む形式2です。採取時の
Lakekeeper 0.15.1＋SeaweedFS 4.55、または0.14.3＋4.53の組を
使用します。PostgreSQLは固定済みの18.6または18.7に対応し、
台帳に記録した同じイメージを補助処理と `compose.restore.yaml` に使います。
形式1の台帳、RustFSを使った採取物、対応する固定イメージの組から外れた採取物は
`verify` で照合できます。代替保存先の復元、CDCのSQLite、監視データ、
ツール群、landingと非公開設定は個別手順で復元します。

1. 復元専用VMまたは外部の投入経路から切り離したDockerホストに、
   採取時のコミットと同版の設定を用意します。DBパスワード、カタログ暗号鍵、
   S3資格情報は、採取時に保全した非公開設定を引き継ぎます。
   `LANDING_DIR` は空の試験用ディレクトリを指定します。
2. 採取側と同じCPUの固定イメージをキャッシュに揃えます。バックアップ
   の `manifest.json` にある `native_core.images` の `catalog-db`、
   `catalog`、`storage` と、
   実行する `operations/backup/backup-native.py` の `PYTHON` 定数にある補助イメージを
   事前に取得します。復元処理はネットワークを使わず、
   足りないイメージを自動取得しません。
3. 暗号化保管先から原本を読み取り専用で参照できるようにし、保存台帳とは
   別経路で保全した `manifest_sha256` を用意します。
   `recovery` にはアプリ・ネットワーク・ボリュームのない別のApp Nameを使い、
   `restore_output` には所有者限定の親にある未作成のパスを使います。

**Bash / Zsh共通**

```bash
python3 operations/backup/backup-native.py restore --project "$recovery" \
  --output "$restore_output" --expected-manifest-sha256 "$manifest_sha256" "$backup"

restore_compose=(
  docker compose --env-file "$restore_site" -p "$recovery"
  -f compose.yaml -f "$restore_output/compose.restore.yaml"
)
"${restore_compose[@]}" config --quiet
"${restore_compose[@]}" up -d --no-deps --no-build --pull never \
  --wait --wait-timeout 160 catalog-db storage
"${restore_compose[@]}" up -d --no-deps --no-build --pull never \
  --wait --wait-timeout 160 catalog
```

復元先のDBが正常停止していることを確認し、2つの展開が完了した場合に
`compose.restore.yaml` が生成されます。`plan.json` のみが残る場合は
部分復元です。作成済みの外部ボリュームは保持されます。失敗原因と
`plan.json` の名前、ボリュームの `foundation-r.restore-project` ラベル、
他コンテナから参照されていないことを確認してから処置を決めます。
`docker compose down --volumes` で外部ボリュームは削除されません。
同じ出力先へ上書きせず、再試行には空の別App Nameと新しい出力先を使います。
標準の通常ファイルとディレクトリのみが対象で、リンク、特殊ファイル、
別マウントのPostgreSQL表領域を使う保全物は事前検査で中止します。

公開再開やDokployへの接続は、採取側で記録した公開世代、2つの業務Gold表の
行数とハッシュ、warehouse ID、Icebergの表IDとメタデータ位置、
Rawの個別SHA-256を
隔離側の読み取り結果と照合した後に行います。カタログ移行や再投入を
照合の前に実行すると、物理復元で元の版を読めたか判断できなくなります。
[合成データによる隔離復元のCI](../../.github/workflows/recovery.yml)
· [Dockerの外部ボリューム](https://docs.docker.com/reference/compose-file/volumes/#external)

### 停止時点をそろえる復旧リハーサル

採用したGitコミット、Composeの追加ファイル、プロファイル、Dokployの
`App Name`、イメージのダイジェストを、復元用の管理記録へ残します。
物理バックアップは元と同じPostgreSQLのメジャーバージョンとアーキテクチャ
の組み合わせに戻し、正常に読めることを確認してからバージョンを変更します。
[PostgreSQL 18のファイルシステムバックアップ](https://www.postgresql.org/docs/18/backup-file.html)

| 保全対象 | 復旧時に必要なもの |
| --- | --- |
| `catalog-db` と `storage` | 同一停止時点のPostgreSQL全体とSeaweedFSデータ。片方だけを別時点から戻すとカタログ参照と実体が食い違います。 |
| CDCの `state` と接続先の保持範囲 | SQLiteファイルのディレクトリ全体、確定offset、購読先のtopic・partitionごとの開始可能位置。`state` はCDC追加構成で保存します。 |
| `landing` とprivate設定 | 未処理原本・完了印・受付票、操作と読取の資格情報、追加機能の鍵・企業CA。アクセス制限と暗号化を適用します。 |
| 追加ツールの状態 | Grafanaの手作業で追加した設定、時系列DB等。構成ファイルで再生成できるものを棚卸しして保全対象に決めます。 |

停止したコンテナのマウント名をDockerのラベルや `volume inspect` で
照合し、指定したボリュームだけを読取専用で採取します。PostgreSQLは
`pg_controldata` のクラスタ状態が `shut down` の時点を選びます。
S3互換ストレージ・カタログ・状態DBのアーカイブには個別のSHA-256を
記録します。アーカイブを接続のない別プロジェクトへ展開する際は、
書込みコンテナの起動前に展開先に既存のファイル・リンクがないことを
調べます。所有者と権限は保存元に合わせます。
[Docker公式のボリュームのバックアップと復元](https://docs.docker.com/engine/storage/volumes/#back-up-restore-or-migrate-data-volumes)

先にDBとS3、次に採取時の版のカタログを起動します。外部の投入、CDC、
Cloudflareへの接続を止め、通常ワーカーを起動する前に、一時コンテナの
読み取り処理で対象表の公開世代、行数、原本ハッシュを照合します。
続けてSQLiteの `PRAGMA integrity_check` と確定offsetを照合します。
復元先が同じKafka consumer groupを使う場合、元と復元先を同時に接続すると
partitionの割り当てが変わるため、切り替え時に元を停止します。

#### 合成データの復元結果

2026-11-24に、独立した2つのComposeプロジェクトで、3領域の停止時点
バックアップと別ボリュームへの復元を行いました。公開世代の生成や
再取込を挟まず、復元した状態を読み取りました。

| 照合対象 | 復元前後の結果 |
| --- | --- |
| 合成ファイルの原本 | S3互換保存先から11件を再取得し、個別SHA-256と台帳が一致 |
| 標準ファイル経路 | 14行のハッシュ、公開世代 `8005438907150430096`、表スナップショット `2810786987315192321` が一致 |
| CDC | offset 0–8の9イベントのハッシュ、公開世代 `6265858029840293004`、SQLite確定offset 8が一致。整合性検査は `ok` |
| 失敗時の扱い | 復元先のSeaweedFSが作る空ディレクトリを認識し、既存のファイルまたはシンボリックリンクが見つかる場合に展開を中断 |

固定合成データに対する読み取り照合は [検証スクリプト](../../tests/integration/native/snapshot_evidence.py)
で再現できます。標準構成のCIでは、採取側と同版で事前ビルドした `lakehouse`
イメージを使い、復元先で次の読み取り処理を実行します。固定合成入力の期待値は
Raw 6件、日次14行、受注20行です。設置先の実データには採取時に記録した
期待値と、それに対応する照合手順を使います。

**Bash / Zsh共通**

```bash
"${restore_compose[@]}" run -T --rm --no-deps --pull never \
  --entrypoint python lakehouse - --physical < tests/integration/native/snapshot_evidence.py
```

外部Kafkaブローカーの
障害復旧、バックアップ間隔、復旧所要時間は導入先で測定してください。

## 公開世代の来歴と保持状態を確認する

対象の `lakehouse` コンテナ端末で、次のコマンドを実行します。
設置先IDは英小文字で始まる63文字以内の英小文字・数字・ハイフンにし、
同じ来歴システムへ出力する設置先同士で重複を避けます。

**Bash / Zsh共通**

```bash
python -m native.lineage --site factory-test
python -m native.catalog_audit
```

省略時はファイル経路の最新公開を確認します。両方とも
`--channel cdc` または `--channel sql`、および
`--release <APIで確認した公開世代ID>` を受け付けます。
64ビットのスナップショットIDは、JSON数値の丸めを避けて文字列で維持します。

- 来歴のJSONLには、その公開世代が採用した派生表の版と、生成した公開マニフェストの版が記録されます。部分公開で設備の旧版を保持した場合も、実際に採用した版を出力します。同じ世代の再出力は同じRun IDと時刻になります。開始時刻の記録がない公開世代は表の版を示す `DatasetEvent` になります。出力先を指定するまで標準出力だけを使います。 [OpenLineageのイベント](https://openlineage.io/docs/spec/object-model/) · [DatasetVersionの仕様](https://openlineage.io/spec/facets/1-0-0/DatasetVersionDatasetFacet.json)
- 保持状態のJSONには、指定世代から参照するBronzeと派生表のメタデータが残っているかを出力します。失われた参照があると終了コード1です。データファイルまで照合する際は、復元環境でのハッシュ比較とGold読取も実施します。
- 複数世代を保持する場合は、業務・設備の公開記録に残る世代ごとに確認します。このコマンドは表やデータファイルを変更しません。外部システムに来歴を保存する場合は、送信先の権限と設置先ID・表名の持ち出し可否を運用者が確認します。

### 公開世代が参照するS3ファイルも調べる

物理復元の照合後やIcebergの履歴整理を検討するときは、
`--objects` で公開世代の参照先を追加で調べます。
選択した経路・世代の公開表、入力表、派生表を対象に、S3 HEADで
Icebergの表メタデータ、マニフェスト一覧、マニフェスト、有効な
データファイルと削除ファイルの存在を確認します。マニフェストにサイズが
記録されている項目は、その値とS3のサイズも比較します。

**Bash / Zsh共通**

```bash
python -m native.catalog_audit --objects --channel files   --release "$release_snapshot_id" --max-objects 2000
```

`storage.all_objects_available` がtrueで終了値0なら、この照合に成功しました。
`issue_counts` の `NOT_FOUND` は存在しないと応答された件数、
`SIZE_MISMATCH` はサイズ不一致です。 `HEAD_FAILED` は権限・疎通を先に
確認します。上限に達した場合や、32 MiBを超えるマニフェストを検出した場合は、
`enumeration_complete` がfalseになり、終了値1を返します。出力は表名、数値と
位置のSHA-256を含みます。原因を調べるときは、管理権限で参照先の位置を同じ
方法でハッシュ化して照合します。

対象は選択したIceberg世代の参照先です。Raw原本のSHA-256、同じサイズの内容の
変化、業務集計の正しさは復元手順とGoldの照合で確認します。履歴整理では
保持する世代をそれぞれ確認し、削除・期限変更の前に別の場所への保全を済ませます。
[Apache Icebergのテーブル仕様](https://iceberg.apache.org/spec/)
· [S3 HEADと権限](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadObject.html)

## イメージと依存のセキュリティ確認

上流イメージのタグとdigestは両方固定し、Pythonの依存は版とhashを
固定しています。配備先で審査に提出するときは、対象コミット、イメージID、
CPUアーキテクチャ、スキャナー版、脆弱性データベースの更新時刻を記録します。
タグが同じであってもビルド時の基点と実行イメージを区別します。

1. 配備したComposeのサービス名とイメージIDは、Dokployの対象サーバーの
   **Docker → Containers** または配備先の `docker compose images` で確認します。
2. 担当者が導入したTrivyで各イメージを調べます。 `image` の値を確認した
   イメージIDへ置き換えます。レジストリへ取得に行かず、Dockerに存在する
   イメージだけを使用します。初回はTrivyの脆弱性DBを取得する通信が必要です。
   社内でDBを配布する場合は [TrivyのDB設定](https://trivy.dev/docs/latest/guide/configuration/db/) を参照します。
3. HIGH以上は、対象のパッケージ、修正の有無、入力やネットワークから
   到達する経路、配備した組織の判断を記録します。上流が発行した修正版は
   digestを更新し、隔離配備、原本・公開世代の照合、復元を行ってから切り替えます。

**Bash / Zsh共通**

```bash
image=REPLACE_WITH_LOCAL_IMAGE_ID
umask 077
trivy image --image-src docker --scanners vuln --severity HIGH,CRITICAL \
  --format json --output image-vulnerabilities.json "$image"
```

2026-11-25 JSTに、BakuのLinux amd64の常駐18サービスで使う
17種類の実行イメージをTrivy 0.76.2で照合しました。脆弱性DBは
2026-11-24 19:04 UTC版です。イメージごとのパッケージ検出はCRITICAL 2件、
HIGH 275件で、そのうち修正版が掲載されていたものはCRITICAL 1件、
HIGH 63件です。同じイメージを使う2つのPostgreSQLサービスは1件分として
集計しています。パッケージに修正版があっても、上流のイメージに含まれるかは
別に確認します。

| 対象 | 検出結果と照合した事実 |
| --- | --- |
| ワーカー・閲覧画面 | 各53 HIGH。直前の同一DBによる比較は各59→53。実行イメージから依存導入用のpipを除き、公式Pythonベースを更新して修正版があった6件を解消しました |
| Grafana OSS | 13.3.2は15 HIGH。直前の同一DBによる13.3.0→13.3.2の比較は54→15 HIGH |
| PostgreSQLイメージの `gosu` | GoのTLSに関するCRITICALを1件検出しました。実イメージの実行ファイルにGoの該当TLSハンドシェイク関数の名前が見つからず、起動時の権限切替に使われます。パッケージ検出は台帳に残します |
| InfluxDB Explorer | Debian BookwormのzlibでCRITICALを1件検出しました。Debianの判定では該当MiniZipはBookwormのzlibバイナリに含まれず、実イメージからもMiniZipのコマンドと対応する共有ライブラリは見つかりませんでした |
| S3とカタログの更新 | 別の隔離環境のSeaweedFS 4.55とLakekeeper 0.15.1では、前の版で各1件あったHIGHは各0件でした |

別に、リポジトリのPythonロック18ファイルに含まれる144の異なる
パッケージ名・版の組合せをPyPIの版別JSONで確認し、掲載された脆弱性情報は
0件でした。これはロックされたPyPIパッケージの照合です。実行イメージに
同梱されるOSや第三者の依存も、配備する構成について確認します。
[Trivyの検出範囲](https://trivy.dev/docs/latest/guide/scanner/vulnerability/)
· [PyPIのJSON API](https://docs.pypi.org/api/json/)
· [Goの脆弱性情報](https://pkg.go.dev/vuln/GO-2026-4337)
· [DebianのMiniZip判定](https://security-tracker.debian.org/tracker/CVE-2023-45853)

### 実行イメージ再検査と修正候補

この記録は公開イメージのLinux amd64に対する確認と、ローカルで作った
検証候補を区別します。本番向けの合格や配備許可を意味しません。

#### 公開イメージの再確認

Trivy 0.76.2の脆弱性DBは2026-11-30 01:09:37 UTC更新版、
Java DBは同日00:59:23 UTC更新版です。除外設定は使っていません。
以下の件数はパッケージごとの検出箇所数で、一意なCVE数ではありません。
HIGHの「修正版あり」はTrivyに修正版が記載された件数で、イメージに
適用済みという意味ではありません。

| 確認対象 | CRITICAL | HIGH（修正版あり / なし） | 配備判定に必要な確認 |
| --- | ---: | ---: | --- |
| Apache Kafka 4.3.2の上流ベース | 1 | 8 / 0 | ブローカーで使用するベースOS。BrotliとExpatの最終実体をOCI復元後に検査します。各HIGHの実行時ロードや到達性は別途評価します。 |
| Debezium Connect 3.7.1.Finalの上流 | 2 | 38 / 0 | 2件とも同じNetty CVEで、Oracle ConnectorとApicurioの配布物に存在し、Kafka Connect本体またはSQL Serverプラグインには検出されませんでした。Fedora 44のOSパッケージ評価は表の件数に含まれません。 |
| PostgreSQL 18.7 Alpineの上流 | 1 | 32 / 0 | CRITICALはPostgreSQL本体ではなく、起動時に権限を落とすgosuのGo標準ライブラリです。gosuの通常経路でTLSの到達性は確認できませんでしたが、検出は除外しません。HIGHの内訳はOS 7件・gosu 25件です。 |
| InfluxDB 3 Explorer 1.12.0 | 1 | 6 / 99 | TrivyはDebian 12のzlibを検出。Debianはzlibバイナリに対象のMiniZipを同梱しないと説明し、実イメージのパッケージ一覧にもMiniZipはありません。既存の実ファイル確認も同じ評価です。 |

- Kafkaは既存の固定したベースとJavaを保ち、Alpineの同系列のパッケージ
  リポジトリからBrotliとExpatの最低版を指定します。2026-11-30の
  v3.24 mainの索引では、Brotliは1.2.1-r0、Expatは2.11.0-r0でした。
  ビルド後は実際に含まれる版を記録し、下限未達なら止めます。
- ConnectはDebeziumの完全タグを維持し、該当する未使用の配布単位を
  取り除きます。個別JARを差し替えず、SQL Server Connector、Kafka
  Connect、既定のJSON Converterは残します。元イメージに削除層を
  追加した検証用アーカイブでは、JavaのCRITICALは0、HIGHは19でした。
  実際に組み立てたイメージの再検査とSQL Server CDCの再受入が必要です。
- Fedora 44はTrivyがOSを識別しても、OS CVEは未評価です。完成した
  ConnectイメージからRPMの名前・Epoch・版・リリース・アーキテクチャ
  一覧を採取し、同系列のFedoraセキュリティ更新と照合してください。
  検証用アーカイブをSyft 1.57.1で棚卸しし、Fedoraの452 RPMと
  署名鍵レコード1件を確認しました。Fedora 44の2026-11-30
  00:27:38 UTC版updateinfoのハッシュを照合し、名前とarchが
  一致したCritical・Importantの45パッケージをRPM規則で比較した
  範囲では、未適用の安定版セキュリティ更新はありませんでした。
  未公表の問題やメタデータにないパッケージまで安全だとは判断せず、
  完成イメージで同じ照合を再実行します。
- PostgreSQL上流の現在タグとリポジトリ内の固定digestは同じでした。
  gosu 1.20の同じ上流ソースを、修正版のGo 1.26.11で再ビルドした
  検証用アーカイブでは、gosuのCRITICALとHIGHが0、OSのHIGHが7でした。
  [ビルドレシピ](../../infra/postgresql/gosu-rebuild.Dockerfile)は検証用
  で、標準のComposeには未適用です。標準の物理復元処理は信頼済みの
  固定イメージを厳格に照合するため、ローカルタグを許可する変更では
  代替しません。固定の新イメージを採用する場合、初期化・既存データの
  再起動・停止バックアップ・隔離復元まで確認します。

#### PoCに限る残存リスクの扱い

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

#### 残る合格条件

[ローカル全件スキャナー](../../tools/quality/image-security-scan.py)には、
棚卸し済みの実行イメージIDを `sha256:` の完全形で1行に1件ずつ
渡します。既定は27件で、タグ・重複・不足を拒否します。Dockerに
存在するイメージ以外を取得せず、DBの更新日時、個別の結果と集計を
新規の非公開ディレクトリへ保存します。修正版ありCRITICALの検出や
OS未評価は非ゼロで終了します。Fedora 44はRPM一覧とベンダー情報の
突合せを追加し、確認できるまで未評価として報告します。完了した
スキャンの件数だけでネットワーク到達性を判断しません。

上記は公開上流と検証候補の確認です。配備対象全体の再ビルド、最終
イメージのIDとスキャン条件の記録、全イメージの再検査を行い、修正版
ありのCRITICALが0になるまで通常のスキャン合格とは扱いません。
上の一時例外はPoCを進める判断だけに適用し、検出結果や合格条件を
変えません。HIGHは修正版の有無に加えて、使用機能、実行時ロード、
ネットワーク到達性、ベース
更新の効果、上流修正待ちを切り分けます。CDCの初回snapshotと変更、
Kafka・Connect別の再起動、OCI復元、誤イメージ拒否、ロールバック、
PostgreSQLの物理復元は使い捨ての検証環境で確認します。

[Nettyの修正版](https://github.com/netty/netty/releases/tag/netty-4.1.137.Final) ·
[Goの脆弱性情報](https://pkg.go.dev/vuln/GO-2026-4337) ·
[DebianのMiniZip判定](https://security-tracker.debian.org/tracker/CVE-2023-45853) ·
[Fedoraの更新情報](https://bodhi.fedoraproject.org/updates/)

## 受入の手順

- `python3 native/check_contracts.py` で業務SQLと契約のhashを照合します。
- Dokployの対象コンテナの **Terminal** から `python -m native.api verify` で固定合成データの11検査を行います。
- 専用の空の検証projectで `tests/integration/native/acceptance.py` を実行し、センサー、公開世代の固定、読み書きトークンの分離、Grafanaのプロビジョニングを確認します。このテストは指定landingへ合成ファイルを書き込みます。
- 会社の受入では、Git取得と認証、デーモンpull、BuildKitの依存取得、配置後の接続、実データと運用上限、バックアップからの復元をそれぞれ確認します。

監視設定の検査は [Grafanaの設定変更手順](../monitoring/MONITORING.md) にあります。契約やソース変更をレビューする場合は、 [品質検査規約](../../CONTRIBUTING.md) とCIの `品質 / Foundation R 標準構成検証` および `品質 / Validate public source` を確認します。
この二つは別の検査です。標準構成検証はCI上でComposeを起動し、合成データで動作を確かめます。SAT（実際の配置先でのシステム受入）やUAT（利用者による受入）の代わりではありません。公開ソース検証は、リポジトリの静的な検査を行います。

### CIの起動条件

[分類別の検査一覧と失敗時の見方](../testing/CI.md) を参照してください。

| イベント | 実行する検査 |
| --- | --- |
| 作業ブランチへのpush | `Validate public source` のみ。Python単体テスト、YAML・JSON・shell構文、静的契約とlint、構成の解決（`docker compose config --quiet`）、履歴を含む公開・秘密検査。5分以内を目標とし、超過しても検査は省かない |
| 同一リポジトリからmainへのPR | 静的検査に加え、関連パスに一致する実動作試験。CDC基盤は `isolated (smoke)` でOCI検査、PoC TLSの接続とSQL Serverの追加イベント1件を確認 |
| mainへのpush（マージ後を含む） | そのコミットの関連パスが一致した場合に、同じStandard・CDC隔離受入をそれぞれ1ワークフロー。静的検査は常に実行 |
| 個別の受入・明示操作 | SQL Server、外部CDC、設備テレメトリなどは関連パスで起動。PRのみを許す既存の隔離試験は引き続きPRのみ。対応済みの手動実行とCDC UI定期スキャンは維持 |

ブランチpushの静的検査はコンテナを起動せず、外部DBや実データを使いません。PR受入はフォークを対象外とします。Markdownだけの修正ではStandard・CDC隔離受入を起動しません。Standardが画面に配布する画像・HTML等は動作入力に含みます。新しい更新で取り消すのは、同じワークフロー・同じPR番号の古い実行だけです。別PRは互いに影響しません。push・手動・定期実行には実行IDと試行番号を使うため、同じmainを検査しても実行中・待機中の別イベントを取り消しません。作業ブランチへのpushでも静的検査を各実行で記録します。取消やスキップは合格扱いにせず、必要な検査を確定させてからマージします。

CDC基盤の完全受入は `main` からの手動実行で、`full-verified`（証明書検証）と `full-poc`（自己署名PoC）から必要な方式を選びます。各方式でスナップショット、変更、再起動、offset、アーカイブ復元、資格情報のカナリアを確認します。実行前後に、専用Compose、合成SQLの資源とローカルOCI別名の残存を確認します。[CIの実行手順](../testing/CI.md#失敗箇所を確認する)
