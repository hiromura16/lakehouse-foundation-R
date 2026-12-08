# CDC Control DBの限定運用

<!-- doc-purpose:start -->
> **役割:** 専用PostgreSQL制御DBの権限分離、導入、診断、バックアップと復旧の手順を確認する。
>
> **対象読者:** 基盤構築担当 / 運用担当
>
> **読むタイミング:** 隔離PoCでCDC制御DBの準備や復旧手順を確認するとき。
>
> **前提となる資料:** [CDC対象テーブルの設定と初期化](<../../docs/setup/CDC-CONFIGURATION.md>)
>
> **次に読む資料:** [標準CDCのRawから隔離復元する](<../../docs/testing/CDC-SHADOW.md>) / [GitHub Actionsの検査一覧と使い方](<../../docs/testing/CI.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../../docs/DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

このモジュールは実行位置、バッチ、停止・障害・再処理のメタデータを持ちます。Raw、Bronze、Quarantine、Silverのデータや状態行は保管しません。SQLiteによるCDC制御状態はありません。pgAdminの画面設定は専用領域に置き、CDC状態と分けます。

## 起動前の準備

1. 既存の `catalog-db` を使用します。既存のLakekeeper DB・ロール・network・PGDATAは変更しません。専用の内部ネットワークと、下記のCDCロール限定接続規則を環境側に設定します。DBの公開ポートは作りません。CDC runtimeが同じ権限を自己発行する経路はありません。
2. 明示の管理者作業で `python -m infra.cdc_control.admin render-hba` を使用し、現在のHBA規則の前に限定規則を追加する計画を作ります。既存規則は順序を含めて維持し、既存構成を保全してから承認済みのPostgreSQL設定経路で適用します。現在のファイルを確認できないときは先に進めません。
3. 管理ターミナルで `bootstrap` を実行すると、専用DB・3ロールを作ります。ロールは初期状態でNOLOGINです。HBA構文だけでは再読込み・負の接続結果を証明できません。設定の再読込みを確認し、承認済みの暗号化経路でSCRAMのパスワードを設定します。専用の一時プローブロールも通常はNOLOGINです。HBAの変更作業中は他の管理者による同時変更を止め、検証前にConsumerへ資格情報を渡しません。
4. `activate-logins` は3ロールをNOLOGINに保ったまま、非権限の一時プローブで対象DBへの正しいSCRAM認証・誤パスワードの拒否・他の全接続可能DBへのHBA拒否を確かめます。稼働中HBAの証明後に専用ロールを開放して実接続を照合し、不一致があれば再びNOLOGINに戻します。既存Lakekeeperロールの通常接続は別の受入で確認します。 開放直後の実接続検査はサーバー時計で最大90秒（元の期限より延長しない）です。すべての検査が通ってから元の期限に戻します。端末割り込みでは再ロックし、強制終了や管理接続喪失で復帰を確認できない場合は、利用者に資格情報を渡さずNOLOGINを管理側で確認します。認証済みセッションの切断機構ではないため、検査完了まで利用クライアントを接続しません。`migrate` をCDCのmigratorで実行します。管理者パスワードはConsumerやpgAdminへ渡しません。
5. 専用の移行ロールでschemaを作り、通常ConsumerにはDML、pgAdminにはreaderの読取りだけを付与します。Consumer用秘密はGit外の所有者限定ファイルを読み取り専用でマウントします。PostgreSQLの非TLSモードは `catalog-db` の専用Docker内部ネットワークに限定し、それ以外はCAを用いた `verify-full` が必要です。

構成名はCLIの `--database`、`--migrator`、`--app`、`--reader` で同じ組を指定します。接続には `--host`、`--sslmode`、TLS時の `--sslrootcert`、管理時の `--maintenance-role` を使います。PGDATA初回初期化フックには依存しません。DB作成直後に中断し、所有と由来の刻印を両方確認できない同名DBが残った場合、CLIは取り込まず停止します。

## 通常運用と復旧

- 取り込みはPostgreSQLの世代確認と協調ライター排他、Iceberg側のコミット結果の照合、Kafka同期commitを組み合わせます。PostgreSQL側だけのロックでIcebergやKafkaを原子的に更新できません。外部状態が曖昧な場合は停止し、resetや自動前進をしません。 旧世代の未完了バッチ再開ジャーナルは、同じsource／partitionの新世代取得と同じトランザクションで `interrupted / CDC_REPLAY_TERMINAL_UNVERIFIED` と記録します。IcebergやKafkaの結果を推定した印ではありません。独立した運用者リプレイ履歴は自動変更せず、世代を失った未完了行は読み取り診断で `unverified` に区別します。
- pgAdminは任意の診断プロファイルです。専用volume・重複しない明示CIDRの内部networkとループバックのTLS入口を使います。 `CDC_PGADMIN_SUBNET` をHBAの `--diagnostics-subnet` と一致させ、既存のカタログ網・制御網等の確認済みCIDRをそれぞれ `--reserved-subnet` で指定します。診断網は対象DBへのreader接続だけ許可し、それ以外はHBA先頭で拒否します。 `activate-logins` に別経路の `--diagnostics-host` を指定し、実際の接続元CIDRで認証境界を確認します。通常はreaderで、登録時のMaintenance DBも専用CDC DBに指定します。リポジトリ内の接続登録JSONに秘密を置かず、DBパスワードは実行時入力にします。管理者・アプリ・移行・Lakekeeperロールを日常診断に使用しません。UIからcheckpointやbatchを直接更新しません。
- `python -m infra.cdc_control.backup_cli` の `backup`、`inspect-target`、`restore` を、承認済みの専用ネットワークから一回ずつ実行します。 `--database`、`--migrator`、`--app`、`--reader`、`--host`、`--sslmode` は環境に合わせ、アーカイブ・レシート・復旧先証跡のパスはそれぞれ `--archive`、`--receipt`、`--target-proof` で指定します。パスワードは端末にだけ入力します。これはCDC専用メタデータの論理保全であり、一般用途のpg_dumpや既存Lakekeeper物理バックアップの代替ではありません。
- バックアップはreaderの単一スナップショットで、固定したCDC専用表だけをPostgreSQLのbinary COPYで保全します。レシートはアーカイブと別の信頼できる経路へ保存します。
- 復旧は、同じPostgreSQLクラスタに専用 `*_restore_*` DBを `bootstrap --restore-target` で用意し、`activate-logins --migrator-only` で移行ロールだけ開放して同じmigrationを済ませます。接続数1、app・readerのNOLOGIN、同時接続なしを確認します。 `inspect-target` の証跡と元から保全したアーカイブのハッシュ（`--confirm-archive-sha256`）を照合してから復旧します。復旧DB・元DBの名前やロールも `--origin-*` で区別します。
- 復旧は固定表の排他と空DB確認から件数確認まで、同じ接続・同じトランザクションで実行します。アーカイブから任意SQLを実行しません。破損、別クラスタ、異なるDB OIDや途中の不一致は停止・ロールバックします。復旧後はIceberg UUID／snapshot、Topic ID、Kafka位置、LSNを照合します。不整合時に位置を自動前進させません。
