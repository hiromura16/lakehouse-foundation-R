# 標準CDCのRawから隔離復元する

<!-- doc-purpose:start -->
> **役割:** 汎用CDCの確定済みRawを、元環境から分離して照合する。
>
> **対象読者:** 基盤構築担当 / 運用担当
>
> **読むタイミング:** 固定したRawスナップショットからの復元を、稼働中の保存先に影響を与えず検証するとき。
>
> **前提となる資料:** [ファイル・SQL・Kafka・設備の入力契約](<../setup/SOURCES.md>)
>
> **次に読む資料:** [運用、バックアップ、受入試験](<../operations/OPERATIONS.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## 汎用Rawからの隔離再処理

復元事故を避けるため、元クラスタの確認位置や対象テーブルを書き替えません。
まずイベントID、Topic ID、RawテーブルUUID、スナップショットを照合します。
専用のKafka・Iceberg・PostgreSQLでのみ復旧確認を行い、確定位置の対応を
立証できない場合はblockedとして報告します。合成障害受入の証跡とは区別します。

確定済み範囲を指定する専用の入口は `python -m native.cdc replay` です。
通常のConsumer起動で再処理は実行しません。隔離した受入環境で、Consumerと
同じ選択設定を読み込ませ、オペレーターが作ったJSONを所有者のみ読出可能な
0600、読取専用マウントの `/run/cdc/replay.json` として追加します。
Kafkaの接続やoffsetの確定はこの入口では行いません。

指定するのは `replay_id`（監査用の小文字16進64桁）、`source_id`、
`cluster_id`、`topic_id`、`partition`、`first_offset`、`last_offset`、
`checkpoint_generation`、`raw_table_uuid`、`raw_snapshot_id`、
`destination_namespace` です。`ReplayRequest.namespace_for` で証跡と範囲から
求めた専用名を使います。1回につき同一partitionの最大1,000配送です。
完了時は派生Bronzeと隔離件数のみを出力します。現用データへの昇格や、
本番環境での動作保証を意味しません。
