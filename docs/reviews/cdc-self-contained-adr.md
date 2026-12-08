# ADR: Foundation Rに閉じたCDC取り込みを追加する

<!-- doc-purpose:start -->
> **役割:** 内包CDCを任意構成として追加する理由、代案、取り消し条件を整理する。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当
>
> **読むタイミング:** 追加構成の採否と責務を設計するとき。
>
> **前提となる資料:** [アーキテクチャと業務契約](<../architecture/ARCHITECTURE.md>)
>
> **次に読む資料:** [Foundation R内包CDCの現状と設計差分](<cdc-self-contained-design.md>) / [内包CDCの権限境界と否定試験](<cdc-self-contained-threat-model.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## 汎用CDCの境界

上流はDBAが管理し、Foundation Rは選択済みのCDCデータを受け取ります。
独自の固定テーブル・移行用ラッパーを持たず、Kafka、Iceberg、PostgreSQLに責務を分けます。
