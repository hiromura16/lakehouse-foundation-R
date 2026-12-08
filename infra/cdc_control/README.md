# CDC Control DBの限定運用

このモジュールは実行位置、バッチ、停止・障害・再処理のメタデータを持ちます。Raw、Bronze、Quarantine、Silverのデータや状態行は保管しません。SQLiteによるCDC制御状態はありません。pgAdminの画面設定は専用領域に置き、CDC状態と分けます。

## 起動前の準備

1. 既存の `catalog-db` を使用します。既存のLakekeeper DB・ロール・network・PGDATAは変更しません。専用の内部ネットワークと、下記のCDCロール限定接続規則を環境側に設定します。DBの公開ポートは作りません。CDC runtimeが同じ権限を自己発行する経路はありません。
2. 明示の管理者作業で `python -m infra.cdc_control.admin render-hba` を使用し、現在のHBA規則の前に4行を追加する計画を作ります。既存規則は順序を含めて維持し、既存構成を保全してから承認済みのPostgreSQL設定経路で適用します。現在のファイルを確認できないときは先に進めません。
3. 管理ターミナルで `bootstrap` を実行すると、専用DB・3ロールを作ります。ロールは初期状態でNOLOGINです。HBA構文だけでは再読込み・負の接続結果を証明できません。設定の再読込みを確認し、承認済みの暗号化経路でSCRAMのパスワードを設定します。既存DBへの接続を検証する前にConsumerへ資格情報を渡しません。
4. `activate-logins` でSCRAM準備済みの専用ロールのみLOGINへ変更し、専用DBだけ接続可、Lakekeeperなど他DBへの接続拒否、既存Lakekeeperロールの通常接続が維持されることを独立した検証環境で確認します。`migrate` をCDCのmigratorで実行します。管理者パスワードはConsumerやpgAdminへ渡しません。
5. 専用の移行ロールでschemaを作り、通常ConsumerにはDML、pgAdminにはreaderの読取りだけを付与します。Consumer用秘密はGit外の所有者限定ファイルを読み取り専用でマウントします。PostgreSQLの非TLSモードは `catalog-db` の専用Docker内部ネットワークに限定し、それ以外はCAを用いた `verify-full` が必要です。

構成名はCLIの `--database`、`--migrator`、`--app`、`--reader` で同じ組を指定します。接続には `--host`、`--sslmode`、TLS時の `--sslrootcert`、管理時の `--maintenance-role` を使います。PGDATA初回初期化フックには依存しません。DB作成直後に中断し、所有と由来の刻印を両方確認できない同名DBが残った場合、CLIは取り込まず停止します。

## 通常運用と復旧

- 取り込みはPostgreSQLの世代確認と協調ライター排他、Iceberg側のコミット結果の照合、Kafka同期commitを組み合わせます。PostgreSQL側だけのロックでIcebergやKafkaを原子的に更新できません。外部状態が曖昧な場合は停止し、resetや自動前進をしません。
- pgAdminは任意の診断プロファイルです。専用volume・networkとループバックのTLS入口を使います。通常はreaderで、登録時のMaintenance DBも専用CDC DBに指定します。リポジトリ内の接続登録JSONに秘密を置かず、DBパスワードは実行時入力にします。管理者・アプリ・移行・Lakekeeperロールを日常診断に使用しません。UIからcheckpointやbatchを直接更新しません。
- `backup.backup` はCDC readerで同じエクスポート済みスナップショットの専用schemaデータと件数を保存します。レシートをアーカイブとは別の承認済み保管経路へ置きます。既存の物理バックアップとLakekeeperは変更対象外です。
- `backup.restore` は別の専用DB・別ロールで、同じmigrationを済ませた空の復旧先だけを受理します。CDC専用表データ・採番以外のアーカイブ項目を拒否し、既存DBの削除や更新は行いません。PGの復旧だけで実行位置を前進させず、Iceberg UUIDとsnapshot、Topic ID、Kafka位置、LSNを通常の再開時と同じ条件で照合します。信頼できないアーカイブを復元しないでください。
