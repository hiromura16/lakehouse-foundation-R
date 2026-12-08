# 内包CDCの権限境界と否定試験

<!-- doc-purpose:start -->
> **役割:** SQLとKafkaを主体別に許可し、異なる権限と入力を否定試験で検証する。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当
>
> **読むタイミング:** 権限や公開境界を設計・レビューするとき。
>
> **前提となる資料:** [Foundation R内包CDCの現状と設計差分](<cdc-self-contained-design.md>)
>
> **次に読む資料:** [内包CDCの受入と配布物の復旧](<cdc-self-contained-acceptance.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## 汎用CDCの境界

CDC app/reader/migratorは異なる権限です。既存カタログDBを共有せず、同じサービスの別DBで接続を拒否します。
SQL Server側のDDL、CDC設定や権限変更はFoundation Rの責務外です。ログに非公開値を記録しません。
