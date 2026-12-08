# Foundation R内包CDCの現状と設計差分

<!-- doc-purpose:start -->
> **役割:** 現行の証拠と未実装範囲を区別し、追加する契約と配置を確認する。
>
> **対象読者:** 基盤構築担当 / 開発・設計担当 / 運用担当
>
> **読むタイミング:** SQL、topic、配備の後続差分を作る前。
>
> **前提となる資料:** [ADR: Foundation Rに閉じたCDC取り込みを追加する](<cdc-self-contained-adr.md>)
>
> **次に読む資料:** [内包CDCの権限境界と否定試験](<cdc-self-contained-threat-model.md>) / [内包CDCの受入と配布物の復旧](<cdc-self-contained-acceptance.md>)
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

## 汎用CDCの境界

Raw、Bronze、QuarantineはIcebergの追記履歴、Consumerの制御状態は専用PostgreSQLです。
Kafkaの位置だけからデータの確定を推測しません。[汎用CDCの設定](../setup/CDC-CONFIGURATION.md) を参照。
