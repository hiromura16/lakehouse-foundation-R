# Foundation R CDCのKafka管理画面（PoC）

<!-- doc-purpose:start -->
> **役割:** 独立した管理UIの認証付き構成と隔離受入の条件を説明する。
>
> **対象読者:** CDC基盤の運用担当者
>
> **読むタイミング:** Foundation R専用Kafkaのtopic・offset・lagをPoCで確認するとき。
>
> **前提となる資料:** [Foundation R CDC Infrastructure](<../reviews/cdc-infrastructure.md>)
>
> **次に読む資料:** 目的別一覧から必要な資料を選びます。
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

Kafbat UIは、Foundation RのKafkaだけをブラウザーで確認・操作する管理者向けツールです。CDC基盤に重ねず、別のComposeプロジェクト `foundation-r-cdc-ui` で起動します。

```text
管理ブラウザー → cdc-ui-ingress（ホスト18513 → コンテナ8080）
                         → cdc-ui（ログイン必須、内部8080のみ）
                       ↓ Kafka内部通信
                     cdc-broker:9092 ← Connect・CDC Consumer
```

この構成は認証付きの内部LANに限定する短期PoC専用です。外部公開、本番、全社展開、恒久運用には使いません。通常起動では下記の固定イメージとGitでレビューした承認記録だけを確認します。

新規既定の接続先は既存の外部ネットワーク `foundation-r-cdc_broker` にある `cdc-broker:9092` だけです。無印側のコンテナ、ネットワーク、ボリュームや資格情報は使いません。Kafka 9092、controller 9093、Connect REST 8083は追加公開しません。 Dockerの内部ネットワークだけではホストへ公開できないため、入口は固定宛先のnginx経由です。Kafbatは外向き通信のないbroker・UI間閉域にのみ参加します。入口は別のブリッジに接続し、brokerネットワークに参加せず、Git外の認証ファイルを持ちません。Connect管理画面はこの初版の対象外です。
既存または個別の名前空間では、起動前に `scripts/cdc_ui.py --namespace-config <絶対パス> check`
を実行し、`up` にも基盤で使用した同じ名前空間JSONを指定します。
Brokerの名前とポート、ネットワーク名、内部プロキシ除外はその設定から一貫して導出します。

## 準備、起動、停止

[CDC基盤の分離運用](../reviews/cdc-infrastructure.md)に従ってFoundation R CDCだけを先に起動します。UI起動はネットワークやKafkaを新規作成しません。以下は非rootのDocker利用者で実行します。

**Bash / Zsh共通**

```bash
python3 scripts/cdc_ui.py init
python3 scripts/cdc_ui.py check
python3 scripts/cdc_ui.py ps
python3 scripts/cdc_ui.py stop
```

`init` は `~/.config/lakehouse-foundation-r/cdc-ui/`（0700）に専用の `auth.properties`（0600）を作ります。生成済みのファイルは上書きせず、資格情報は環境変数や標準出力に展開しません。安全なローカル画面でこのファイルを開き、`spring.security.user.name` と `spring.security.user.password` に記載された値でログインしてください。画面共有、CIログ、Gitに貼らないでください。

ダイジェスト変更時、関係PRの検証時、定期再評価時にスキャンします。毎回の起動・再起動前には行いません。手動で再評価する運用者は配布元とチェックサムを確認したTrivy 0.76.2を使用します。既存の設定やキャッシュを読み込まないよう、新しい0700の作業ディレクトリを作り、環境を初期化して下記を実行します。ignoreやseverityの絞り込みは使わず、OSとJARの両方を最新の脆弱性DB／Java DBで検査します。失敗時に古い証跡を転用せず、正常終了時の生JSON（0600）を改変せず保管してください。このJSONの型・内容の照合は署名や実行証明の検証ではありません。ツールおよびDBの出所と検査の正常終了は運用者が確認します。

入口nginxの臨時例外は、下記の固定AMD64イメージ上で、Trivyが
`UNKNOWN` とした次の2 CVE・最大5パッケージ行だけです。Alpine Secdb
由来で、報告の状態が `fixed` かつ次のインストール版・修正版と
完全一致する行だけが該当します。`fixed` は修正版が配布されている
という意味で、固定イメージの中で更新済み、または脆弱性がないという
意味ではありません。重大度が判明した行は通常の判定を受け、入口の
`CRITICAL` は例外なく停止します。

| CVE | 対象パッケージ | インストール版 → 修正版 |
| --- | --- | --- |
| CVE-2026-140044 | `busybox`、`busybox-binsh`、`ssl_client` | `1.37.0-r31` → `1.37.0-r32` |
| CVE-2026-120666 | `libcrypto3`、`libssl3` | `3.5.9-r1` → `3.5.10-r0` |

現行の固定イメージには、この例外が適用されています。適用範囲は、
認証付き隔離LANの短期PoCと、この固定Nginxの5行です。入口を更新する際に
修正版と新しいスキャン結果を確認し、承認記録とCIの条件を同じPRで更新します。

**Bash / Zsh共通**

```bash
umask 077
trivy_bin="$(command -v trivy)"
scan_dir="$(mktemp -d "$HOME/.config/lakehouse-foundation-r/cdc-ui/scan.XXXXXXXX")"
digest="sha256:c27b26c5f42cb3c9dca61c0f05dbd7cde1854b0f82f0c7536f2946f753d72063"
env -i PATH=/usr/bin:/bin HOME="$scan_dir" TMPDIR="$scan_dir" \
  "$trivy_bin" image --config "" --cache-dir "$scan_dir/cache" \
  --ignorefile /dev/null --pkg-types os,library --image-src remote \
  --platform linux/amd64 --scanners vuln --list-all-pkgs --format json \
  --output "$scan_dir/scan.json" "ghcr.io/kafbat/kafka-ui@$digest"
ingress_digest="sha256:0616b208d25086f7a903e993626c56193787307fec4423bf7d3ce77194d2b1c5"
env -i PATH=/usr/bin:/bin HOME="$scan_dir" TMPDIR="$scan_dir" \
  "$trivy_bin" image --config "" --cache-dir "$scan_dir/cache" \
  --ignorefile /dev/null --pkg-types os,library --image-src remote \
  --platform linux/amd64 --scanners vuln --list-all-pkgs --format json \
  --output "$scan_dir/ingress-scan.json" "docker.io/library/nginx@$ingress_digest"
chmod 600 "$scan_dir/scan.json" "$scan_dir/ingress-scan.json"
```

起動前に、隔離されたインターフェースまたはファイアウォールでアクセス元を制限し、外部公開がないことを実機で確認します。`--isolated-poc` は運用者が境界を確認したことの申告であり、スクリプトがネットワーク分離を証明するものではありません。

**Bash / Zsh共通**

```bash
python3 scripts/cdc_ui.py up --isolated-poc
```

`up` はGitでレビューした `infra/cdc-ui/image.lock.json`、照合コード、Composeに実際に渡る両イメージの固定ダイジェストとAMD64設定を確認します。起動には固定イメージと一致するGit上の承認記録が必要です。承認を終えるときは運用担当が記録を更新します。24時間はスキャン証跡の鮮度条件です。旧手順の `--scan-report` と `--ingress-scan-report` は互換用として受理し、引数の値は起動条件から除外します。Trivy DBとCISA KEVを参照するのはCIと再評価の工程です。固定済みイメージがローカルに揃っていれば、通常起動にスキャン用の外部通信は不要です。不足時はDockerが固定ダイジェストだけを配布元から取得するため、完全なオフライン運用では承認済みのイメージを事前に用意してください。

既定のアクセス先は `http://127.0.0.1:18513` です。別端末からのみ使う隔離LANのPoCでは、ホスト側のGit管理外設定で `LAKEHOUSE_BIND_IP` に隔離LAN側のIPv4アドレスを指定することを推奨します。全インターフェースでアクセス元が制限されると実機で確認した構成に限り、従来どおり `LAKEHOUSE_BIND_IP=0.0.0.0` も使えます。`http://<VMのLANアドレス>:18513` に接続します。必要なら `CDC_UI_PORT` を変更できます。明示しない環境変数はローカル既定に戻り、リポジトリの `.env` は読まれません。運用の起動・停止は同じ設定で行ってください。

`0.0.0.0` はLANだけでなく全IPv4インターフェースにバインドします。ホスト側で許可する送信元を絞り、外部転送や公開はしないでください。HTTPは資格情報、セッション、データを暗号化しないため、この設定は合成データだけの隔離PoC用です。共有・実データ用途では、外部にTCPポートを直接公開せず、組織管理下のHTTPS出口とアクセス制御を使用してください。Kafka情報を取得するにはログインが必要です。上流のログイン実装は専用のCSRF検査を行わないため、ブラウザーのセッションCookieをSameSite=Strictにしても、同一サイト内の別オリジンからの書込みを完全には防げません。共有ネットワーク用途では、HTTPSに加えて、書込み元のOriginを検査する認証ゲートなどが必要です。ヘルスチェックはプロキシを通らず、Kafkaへ書き込みません。

## 画面の読み方

- **Topics** の一覧からトピックを選ぶと、分割単位であるpartitionと各パーティションの開始・終了offset（レコード位置）を確認できます。終了offsetは一般に次に書き込む位置です。
- **Messages** で、partitionと開始条件を選んで検索します。payloadはメッセージ本体、keyは振り分け・識別に使う値、headersは付加情報、timestampは記録時刻です。Debeziumの変更データでは `before`、`after`、`op` を見ると変更の意味を把握できます。
- **Consumer groups** のlag（未処理の目安）は終了offsetとグループが確定したoffsetの差です。比較するときは同じpartitionと測定時点を使います。
- 診断時はConnect内部トピックやDebezium schema historyを**読むだけ**にしてください。内部トピックの内容には設定情報が含まれ得ます。外部へコピーしないでください。

## 閲覧専用モード

状態確認だけなら、`--read-only` を明示します。通常モードと同様にログインが必要で、
認証後にtopic、partitionとoffset、consumer groupとlag、メッセージを確認できます。
Kafbat v1.5.1ではクラスタの `readOnly` を有効にすると、
[上流のサーバー側WebFilter](https://github.com/kafbat/kafka-ui/blob/v1.5.1/api/src/main/java/io/kafbat/ui/config/ReadOnlyModeFilter.java)
が対象クラスタの更新を拒否します。ユーザー別RBACや、動的構成による切り替えではありません。
さらに入口サーバーで閲覧メソッド（ログアウトの `GET /logout` を含む）と
`POST /login` のみを転送し、それ以外は403で拒否します。MCPと動的構成は無効のままです。
これはこのUIの入口とAPIに対する制限であり、Kafkaへ直接接続する別のクライアントの
権限を変更しません。

**Bash / Zsh共通**

```sh
python3 scripts/cdc_ui.py --read-only check
python3 scripts/cdc_ui.py --read-only --isolated-poc up
python3 scripts/cdc_ui.py --read-only ps
python3 scripts/cdc_ui.py --read-only stop
```

個別のbrokerへ接続する場合は、同じ名前空間JSONを `--namespace-config` でも渡します。
既定値は引き続き `127.0.0.1:18513`。閲覧専用と通常モードは別のComposeプロジェクト
で、片方の停止がもう片方のUIやbrokerを止めることはありません。同じホストで並行起動
する場合は別の未使用ループバックポートと別のブラウザープロファイルを使ってください。
起動には従来どおり隔離PoCの明示と固定イメージの承認が必要です。通常モードの既存操作
は変わらず、次の書込み試験は専用合成環境の通常モードでだけ行います。

## 合成データで書き込みを試す

管理者としてログインし、**Topics → Add a Topic** で専用の試験名（例：`poc-ui-synthetic`、partition 1、replication factor 1）を作成します。作成したトピックの **Messages → Produce Message** から、キー `demo-key` と合成JSON（例：`{"kind":"synthetic","value":1}`）を送信します。検索条件を調整して、同じキーと本文を再読取します。設定確認は試験トピックの **Settings** で行います。

隔離CIでは通常モードで作成・送信・再読取に成功しなければ失敗とします。
閲覧専用モードでは同じ合成データを読み取り、作成・送信・topic削除・メッセージ消去・
設定変更・consumer group削除・offset削除とリセットを403で拒否すること、brokerの
実データとoffsetが不変であること、ログアウトすると認証が必要になり旧セッションも
再利用できないことを検査します。このUIが閲覧専用で403を返す場合と、通常モードで
接続先のACL等により書込み権限が不足する場合は区別します。

試験後に消す場合は削除対象名を再確認してください。既存の専用brokerは `delete.topic.enable=false` のため、UIが削除操作を表示してもbrokerが拒否します。評価のためにこの保護を変更してはいけません。掃除が必要な隔離受入環境では、試験に使った使い捨てスタックとデータ領域を、その環境の手順で破棄します。

**危険操作:** topic削除、groupのoffset変更、message削除は、データ喪失・欠落・再処理につながります。実行前に対象と影響を確認し、試験トピック以外では行わないでください。`__consumer_offsets`、`foundation-r-cdc-connect-config`、`foundation-r-cdc-connect-offset`、`foundation-r-cdc-connect-status`、Debezium schema historyを変更・削除するとCDCが停止したり再開位置やテーブル定義を失ったりします。Connectorの削除・再設定もこのUIから行いません。ログイン利用者には書込み機能があるため、管理者専用にしてください。

## 分離、バックアップ、確認

- UI停止はUI専用Composeだけに作用し、Kafka、Connect、Connector、Consumerは停止しません。承認失効後も `stop` / `ps` は使えますが、従来どおり認証ファイルとローカル設定は必要です。UI停止後も合成CDCの変更が流れることを隔離受入で確認します。
- UIのクラスタ設定はComposeにあり、再起動後も同じです。永続ボリュームは追加しません。復旧に必要なUI用のGit外ファイルは認証ファイルとサイトのbind設定です。認証ファイルのバックアップは暗号化し、復元時に所有者と0700／0600を確認します。brokerデータのバックアップは既存CDC基盤側で管理します。
- `python3 scripts/cdc_ui.py check` で設定を検証します。Docker上で `cdc-ui` の接続先が専用brokerとUI間閉域だけ、追加ホスト公開が入口の18513だけ、無印のリソースが参照されないことを確認します。
- v1.5.0には[上流が公表した重大な脆弱性](https://github.com/kafbat/kafka-ui/security/advisories/GHSA-g5jv-4pv5-fwjq)があります。対象候補は修正版v1.5.1の固定linux/amd64 manifestだけです。上流の修正とは別に、TrivyがSpring WebFlux 6.2.19に報告するCVE-2026-47890とCVE-2026-47892の2件を、短期PoCの残留リスクとして個別に扱います。評価を変更したり、スキャナーから除外したりしません。CIと再評価では照合したイメージ・設定digest、OSとJAR両方の証跡、24時間以内の検査を要求し、別のCRITICAL、重大度不明、証跡の欠落を拒否します。証跡の作成元や最新のDBは運用者も確認してください。
- [CISA KEVカタログ](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)の2026-12-03 JST確認では両IDの掲載はありませんでした。未掲載という結果だけで悪用や安全性の有無は判断できません。運用者は定期再評価時に入口の2件も含めKEVを確認します。いずれかが新たに掲載された場合や公開範囲を広げる場合、本番・恒久運用に移す場合は、現承認を無効とし、稼働中のUIを止めて再承認まで起動しません。固定ダイジェストの変更や[Kafbatの新しい公式リリース](https://github.com/kafbat/kafka-ui/releases)も再評価の対象です。記録はGitレビューで更新し、古い承認版を再利用しないでください。

## 隔離受入

1. 合成データ専用で、無印を起動していない使い捨て環境を使います。固定digestの検査証跡を作成し、独立レビューと必要なCIを確認します。Foundation RのCDC基盤を起動し、broker・Connect・Consumerの状態を記録します。
2. UIだけを起動し、`healthy` と唯一のクラスタ `Foundation R CDC` を確認します。隔離LAN上の別ブラウザーで18513に接続し、ログインなしではKafka画面とAPIが利用できず、正常なログイン後は利用できることを確認します。レスポンスでセッションCookieの `HttpOnly` と `SameSite=Strict` を確認します。
3. Connect内部トピック、schema history、合成CDCトピックを表示します。partitionの開始・終了offset、メッセージのkey、payload、headers、timestamp、groupとlagを確認します。
4. 通常モードのUIから専用試験トピックを作成し、合成メッセージを送信・検索・再読取します。内部トピック、schema history、CDCトピックへは書き込みません。同じ合成brokerに閲覧専用UIを接続し、ログイン前の拒否、ログイン後のtopic/offset/group/lag閲覧、試験topic作成・送信・削除の拒否を別々に確認します。
5. UI再起動後にクラスタ設定が残り、UI停止中にも合成CDCデータが流れることを確認します。ホスト公開はUIだけ、追加の9092・9093・8083公開や無印リソースの参照がないことを確認します。最後にStandardと既存CDCの回帰検査を行います。

GitHub Actionsの `運用・UI / Foundation R CDC UI 隔離受入` は、専用Linux amd64 runnerの合成brokerとこのUI定義を用い、通常のログイン、topic/message操作、lag、UI再作成および停止中のbroker独立性を検査します。実行ID・試行番号でDocker資源を区別し、合成brokerはホストへ公開せず、ホスト側のUIバインドはrunnerのループバックに限定し、別クライアントはbrokerと分離した閉域ネットワークから同じUIへ接続します。このジョブは実環境でのLAN到達性や実Connectの動作を保証しません。既存のStandard／CDCジョブの結果も別途確認します。隔離受入ランナーに限り、UI起動前に同じ実行で取得した証跡を読み直し、欠落・不適合なら起動しません（Trivyの再実行はしません）。通常運用の `up` は証跡を読みません。既定ブランチでは毎週火曜09:17 JSTを目安に同じ固定イメージを自動で再スキャンします。定期ジョブではDockerサービスは起動しません。担当者は新規検出・未評価・検査失敗・定期実行の欠落を確認し、判断が済むまで現承認での運用を中断します。
