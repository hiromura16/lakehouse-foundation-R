# 内包CDCの受入と配布物の復旧

<!-- doc-purpose:start -->
> **役割:** 連結試験、成果物の復元、WAN断、後続PRの合格条件を定める。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当
>
> **読むタイミング:** 試験やサイト受入を計画するとき。
>
> **前提となる資料:** [Foundation R内包CDCの現状と設計差分](<cdc-self-contained-design.md>) / [内包CDCの権限境界と否定試験](<cdc-self-contained-threat-model.md>)
>
> **次に読む資料:** 目的別一覧から必要な資料を選びます。
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## 汎用CDCの境界

合成環境で単一・複合・主キーなしの表、初回snapshot、追加・更新・削除、再起動・再処理、障害時停止を検証します。
SQL ServerやKafkaの密結合を避け、実際のトピックと保存先の境界を観測します。
