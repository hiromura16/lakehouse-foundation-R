# CDC基盤CI：OCIビルド、セキュリティ、機能受入の分離

<!-- doc-purpose:start -->
> **役割:** 同一Kafka OCIの暗号化受け渡しと、CDC基盤の独立した検査を整理する。
>
> **対象読者:** CDC基盤の運用担当者
>
> **読むタイミング:** 隔離CIを設定するときや、セキュリティと機能受入の結果を区別するとき。
>
> **前提となる資料:** [Foundation R CDC Infrastructure](<../reviews/cdc-infrastructure.md>)
>
> **次に読む資料:** 目的別一覧から必要な資料を選びます。
>
> **文書一覧:** [目的・読者から探す文書マニフェスト](<../DOCUMENTATION-MANIFEST.md>)
<!-- doc-purpose:end -->

対象はGitHub-hostedの使い捨てLinux amd64ランナーです。既存の実行条件、
`smoke`・`namespace`・`full-verified`・`full-poc` の選択、Kafkaの固定OCIと
既存検査を維持します。Bakuや社内VM、実データ、ローカルPoCの
イメージ承認はこのCIに使いません。
Connectは機能受入時に公式Quayの `quay.io/debezium/connect:3.6.4.Final` を起動します。
この文書はCDC基盤の検査を扱い、[汎用CDCの必須2件](../operations/GENERIC-CDC.md#pocのマージ判定)とは区別します。

| ジョブ | 責務 |
| --- | --- |
| `transport-ready` | 許可したイベントの同一試行でCI転送鍵の設定だけを確認する。checkoutせず、秘密の値は出力しない。 |
| `build-oci` | Kafkaを1回だけビルド。アーカイブのSHA-256、manifest、config、選択platformとロード後のIDを検査し、元イメージの確認と合成のイメージ検証を行う。 |
| `security-gate` | 同一実行・同一試行・同一checkoutのKafka OCIを復号・再照合・ロードし、Kafkaの既存Trivy検査を実行する。 |
| `functional-cdc` | 同じKafka OCIを別のrunnerで復号・再照合・ロードし、公式Connectを起動して合成SQL ServerのCDCを検証する。セキュリティの合否とは別に結果を出す。 |
| `isolated (...)` | 従来のチェック名。転送の事前確認を含む4ジョブすべてが `success` の場合だけ成功する。失敗・未実行・キャンセルを成功としない。 |

## リポジトリの事前設定

公開リポジトリのArtifactsには外部からアクセスできるため、生のOCIや生ログは
アップロードしません。承認された管理者が、この用途専用に生成したage X25519の
公開鍵（age v1.4.0では `age-keygen -pq=false` を明示）をActionsのrepository variable `CDC_INFRA_OCI_AGE_RECIPIENT` へ、
対応する秘密の1行のみをActionsのrepository secret
`CDC_INFRA_OCI_AGE_IDENTITY` へ設定します。既存の個人・社内・デプロイ鍵を
転用しません。値をPR、チャット、シェル履歴、Gitへ貼り付けないでください。
秘密鍵は、ソースをチェックアウトしない事前ジョブの形式検査と、二つの消費側の復号ステップにだけ渡します。ビルドには渡しません。

ageは[公式v1.4.0のLinux amd64配布物](https://github.com/FiloSottile/age/releases/tag/v1.4.0)
をSHA-256固定で取得します。ビルドは実行番号・試行番号付きの暗号文1ファイルだけを
アップロードします。この個人リポジトリの管理者 `hiromura16` が起こした同一リポジトリの
本人作成PR（宛先main）と、本人によるmainのpush・手動実行だけを対象にします。
元の実行者・再実行者・PR作成者それぞれを確認し、fork PR、Dependabot等のbot、
第三者、対象外イベントでは受入ジョブを起動しません。`pull_request_target` は使いません。
PRはGitHubが作った合成マージrefのSHAを照合します。PRのhead SHAと同じとはみなしません。
鍵の未設定・形の不正は事前確認で停止します。
事前確認も現在の試行の成功を必要とするため、失敗したジョブだけを再実行しても復号しません。
読取側は同じworkflow runのproducerが返した明示的なartifact ID、
GitHubの配布ハッシュ、復号時の検証、受け渡し証跡のSHA-256、実行・試行・Git SHA、
個々のOCI tar・manifest・config・ロード後のIDをすべて照合します。別試行の
アーカイブ、未設定の鍵、暗号化失敗、イメージの不一致を許容せず、未検証tarや
ローカルイメージにフォールバックしません。再試行する場合は「すべてのジョブを再実行」
を選びます。暗号文の保持は1日です。各ジョブは成功・失敗時に専用一時領域を削除し、
復号鍵ファイルは復号・復号失敗の終了時に破棄します。強制停止時には使い捨てrunner
の破棄が最終境界です。

鍵を切り替えるときは先に該当workflowの実行中・待機中のrunをキャンセルし、旧鍵で
暗号化した未失効Artifactsを削除します。管理者が新しい専用鍵の公開変数と秘密を
同じペアに更新し、同一試行の両検査が通ることを確認します。漏えいが疑われる場合は
旧secretと公開変数を削除し、旧鍵で暗号化したダウンロード済みのコピーまで回収・
失効できるとはみなしません。停止・削除した状態では未設定で停止し、平文転送に
切り替わることはありません。鍵の値をジョブ出力、Artifact、URL、ログに書きません。

集約チェックが成功しても、公開やデプロイを承認するものではありません。通常の
レビューと公開承認は別途必要です。セキュリティ失敗時でも機能試験の結果を読めますが、
それをセキュリティ検査成功や公開許可に読み替えません。
