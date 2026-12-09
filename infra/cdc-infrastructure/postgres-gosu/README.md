# PostgreSQL: gosuのみ差し替える候補

<!-- doc-purpose:start -->
> **役割:** 公式PostgreSQLイメージの設定を残すgosu更新案と、採用前に必要な確認を整理する。
>
> **対象読者:** 開発・設計担当 / セキュリティ・レビュー担当
>
> **読むタイミング:** 隔離試験で候補イメージの真正性、脆弱性、起動・再起動を確認する前。
>
> **前提となる資料:** [Foundation R CDC Infrastructure](<../../../docs/reviews/cdc-infrastructure.md>)
>
> **次に読む資料:** [GitHub Actionsの検査一覧と使い方](<../../../docs/testing/CI.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../../../docs/DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

通常CDCに例外を持ち込まず、公式 PostgreSQL 18.7 Alpine 3.24 の
既存の ENTRYPOINT、CMD、USER、PGDATA、VOLUME を維持する試作。
稼働中の Compose、現行CI、PR #90 の設定は変更していない。

- 公式OCIのindex `0115267a…` から検証した linux/amd64 子manifest
  `68e33adb…` を両ステージで固定する。
- [gosu 1.20公式リリース](https://github.com/tianon/gosu/releases/tag/1.20)
  のコミット `29b939aa5bd4dc588af765b8248f6e39150d2565` と、
  その公式ソースアーカイブのSHA-256を固定する。
  公式バイナリが使っている旧Goで再ビルドしない。
- [Go公式配布](https://go.dev/dl/)の Linux amd64 1.27.4 アーカイブと
  公式SHA-256を固定する。Go標準ライブラリ修正範囲は
  [GO-2026-4337](https://pkg.go.dev/vuln/GO-2026-4337) を参照。
  モジュールは公式プロキシとチェックサムサービスだけから取得し、
  ソースのgo.sumで検証。依存取得後のビルドはネットワークなし。
- 最終段は同じ公式イメージに `/usr/local/bin/gosu` だけを上書きする。
  旧バイナリは元レイヤーに残るため、全履歴レイヤーを検査してゼロ件と
  は言わない。稼働する結合ファイルシステムを現行の検査設定で確認する。

## 採用前に必須

1. 使い捨てのamd64ランナーで、信頼済み固定BuildKitを使いOCIを作る。
   upstream index→子manifest→configと、生成OCIのmanifest・config・
   レイヤーの実ハッシュを照合。元イメージの設定と一致し、最終層が
   gosuだけを追加していることを検査する。起動・検査用のOCIはこの1回だけ
   ビルドし、同じ生成物を使い続ける。再現性を主張する場合に限り、別途
   同条件でビルドしてバイナリハッシュとOCI差分を比較する。
2. 生成した実イメージを同じランナーで既存の固定Trivy・最新DBで検査。
   検証済みmanifestと実際に起動したイメージmanifestの一致、
   Trivyの `Metadata.ImageID` と検証済みconfig digest（manifestとは別）の
   一致、および順序付きRootFS DiffIDの一致を必須とする。
   Alpine OSパッケージ一覧と、
   `usr/local/bin/gosu` の Go 標準ライブラリ `v1.27.4` を必須とし、
   CRITICALは修正版の有無を問わず0件。新しい例外は禁止。
   `postgres_gosu_evidence.require_postgres_gosu_report` は同一IDを確認した
   スキャナー報告に対する追加検証であり、実イメージ結合の代替ではない。
3. 新規ボリュームで `POSTGRES_DB`・`USER`・`PASSWORD` と
   読み取り専用HBAの初期化、SQLアクセス、再起動後の同じデータを確認。
   検査したOCIを再構築せず同じコンテナ受入で使う。合成環境の
   ボリューム以外には触れない。

この試作はオフライン単体テストのみ。Dockerでのビルド、現物スキャン、
Compose起動、デプロイ、既存ボリュームの互換性は未確認。
