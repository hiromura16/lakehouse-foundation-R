# 公式 DuckDB UI 2.0.1 の隔離 PoC（実験的）

<!-- doc-purpose:start -->
> **役割:** 公式 DuckDB UI を合成データで試し、起動、公開範囲とライブ連携の制約を整理する。
>
> **対象読者:** 基盤構築担当 / データ利用担当
>
> **読むタイミング:** 標準環境を変えず、隔離 PoC で公式画面と SQL を確認するとき。
>
> **前提となる資料:** なし。必要な用語は本文で確認します。
>
> **次に読む資料:** 目的別一覧から必要な資料を選びます。
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

標準の Explorer とは別です。Docker 公式の v2.0.1 CLI と DuckDB 署名付き
`ui` 拡張を使います。Notebook に SELECT や EXPLAIN ANALYZE などの SQL を
入力し、結果とスキーマをブラウザーで確認できます。標準・CDC は変更しません。別 Compose を明示起動する実験的機能です。
受入は Docker コンテナとは別に起動した同一 GitHub-hosted runner 上の
Chromium から、ホストのループバック経由で確認します。物理的に別の LAN 端末や
社内環境での実地検証とは異なります。公式 UI の任意の
グラフ機能・全データ型・全プロファイル表示も、この受入の対象外です。

## 合成データでの起動

Linux amd64、Docker Compose、公式拡張取得先と公式 UI 配信先への通信が必要です。
次は公開して差し支えない合成データだけの例です。既存 DB、実データ、匿名化した
実データ、実環境の資格情報・トークン・秘密鍵を指定しないでください。

**Bash / Zsh共通**
```sh
fixture=$(mktemp -d)
chmod 755 "$fixture"
docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" \
  --volume "$fixture:/fixture" --interactive --entrypoint /duckdb \
  docker.io/duckdb/duckdb:2.0.1@sha256:81200e5c153c6380ddf187f39e1a55b13a2dbf4bcf4a552f54c9fb2d2d4945cf \
  /fixture/published.duckdb < tests/integration/duckdb-ui/fixture.sql
chmod 444 "$fixture/published.duckdb"
export DUCKDB_UI_PUBLISHED_DB="$fixture/published.duckdb"
docker compose --project-directory . -f tests/compose/compose.duckdb-ui.yaml up -d --build
```

同じホストのブラウザーで `http://127.0.0.1:18514/` を開きます。
母体の CLI はコンテナ内の localhost:4213 のみで待ち受け、ホストへは専用 HTTP 入口だけを公開します。

```sql
SELECT version();
SHOW DATABASES;
SHOW ALL TABLES;
SELECT event_day, units FROM published.gold.daily_totals ORDER BY event_day;
EXPLAIN ANALYZE
SELECT sum(units) FROM published.gold.daily_totals;
```

`docker compose --project-directory . -f tests/compose/compose.duckdb-ui.yaml restart engine` の後も Notebook の
保存先は同じ専用ボリュームです。保存を明示するには Notebook actions の Rename から名前を付けてください。停止は `docker compose --project-directory . -f tests/compose/compose.duckdb-ui.yaml down`
です。保存した Notebook を残したい場合は `-v` を付けないでください。
公開スナップショットを入れ替えるときは UI を停止し、別ファイルとして検証した後に
再作成してください。クエリ中のファイルを上書きしないでください。

## 通信・権限・未対応

- ビルド時は固定した DuckDB 2.0.1 CLI の `INSTALL ui FROM core` で公式配布元から取得し、展開済み拡張の SHA-256 を固定値と照合します。続くステップはネットワークなしで `LOAD ui` を行い、公式 core 署名を検証します。取得拒否・ハッシュ不一致・署名不合格の場合は失敗し、別配布元や未署名の拡張には切り替えません。
  実行時は署名なし拡張、依存拡張の自動取得・読み込み、一般の外部ファイルや通信を
  許可しません。分析設定はロックし、2 スレッド、エンジン 3 GB、コンテナ 4 GB とします。
  SQL を使える閲覧者は全員同じローカル Notebook 状態を共有します。
- 公式の UI 資材は UI 拡張が `https://ui.duckdb.org` から取得します。エンジン用の
  内部ネットワークには既定の外向き経路を持たせず、固定ホスト HTTPS CONNECT のみを
  別サービスで中継します。完全オフラインでのビルド・初回表示・運用は対象外です。
  ブラウザー側のキャッシュや公式 CDN の状態に依存し、公式配信のスクリプトは
  表示データへアクセスできます。資材は拡張バイナリのハッシュでは固定されないため、
  公開可能な合成データだけを使います。
- 公式配信先で HTTP 403 等のアクセス拒否が出たら安全側で止めます。別の配信元に
  切り替えたり、ヘッダー・ネットワーク経路・資格情報を変えて拒否を回避したり
  しません。管理者が正式な短期例外を承認する場合に限り、公式宛先、許可する
  送信元と対象端末、目的、責任者、承認と期限、期限後の撤回・再評価条件を記録します。
  このリポジトリは例外の承認、配備、接続許可を行いません。
- 既定はループバックです。認証なしで同一の隔離されたプライベート LAN に一時公開する場合は、先にファイア
  ウォールで許可元を限定し、`DUCKDB_UI_BROWSER_HOST` に RFC 1918 の端末 IP、
  `DUCKDB_UI_BIND_IP` にその IP（推奨。全インターフェースがどうしても必要な場合だけ `0.0.0.0`）、
  認証なしを了承する `DUCKDB_UI_ACCEPT_UNAUTHENTICATED_LAN=yes`、
  外部経路がなく許可端末に限定したことを運用者が確認した
  `DUCKDB_UI_LAN_ISOLATION_ATTESTED=yes` を両方設定します。利用時もその IP と
  固定ポート 18514 を指定してください。明示同意がなければ UI 入口のプロセスは
  起動しません。事前検査は `sh infra/duckdb-ui/start-ingress.sh --check` です。
  設定値は運用者による宣言です。プログラムがファイアウォール・NAT・トンネル
  の実態を検証するわけではありません。
  許可された限定端末だけが入る社内プライベート LAN の短期検証に限り、実際の
  接続や配備は別承認です。インターネット、社内の共用・全社ネットワーク、本番に
  公開しません。
  より広い運用には HTTPS、認証、権限、監査を別途設計します。
- **未完了: Lakekeeper / Iceberg のライブ公開カタログ接続。** 現行 Lakekeeper の
  `allowall` と倉庫の書き込み・管理権限を、任意 SQL のブラウザーへ渡せません。
  この PoC は合成ファイルの `published.silver` / `published.gold` を参照するだけ
  で、ライブ連携ではありません。公開世代に絞った独立した読取専用メタデータ／
  データ経路、Raw・Bronze・非公開 SQL 経路の隔離、短命で厳密にスコープした
  認証または信頼できる読取アダプター、公式 UI 配信のデータ信頼境界の決定が必要です。
  既存の資格情報、Writer ネットワーク、倉庫ボリュームを使い回さないでください。
  実データへの接続はこの PoC とは別の審査・PRで扱います。

公式資料: [DuckDB UI](https://duckdb.org/docs/2.0/core_extensions/ui) /
[DuckDB Docker](https://duckdb.org/docs/1.4/operationsmanual/duckdbdocker) /
[UI 拡張実装](https://github.com/duckdb/duckdb-ui)。
