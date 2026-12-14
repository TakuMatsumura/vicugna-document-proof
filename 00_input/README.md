# Vicugna document proof の構築インプット

日本語の原稿や提出書類をローカルで検査し、指摘箇所・根拠・未検証を返す汎用CLI。 最初は指定欄・未入力の検査と結果形式を固める。ファイルの上書きや承認を行わない。

**初回作業は [P01](04_first_task.md)。** このディレクトリには要件と着手用データを格納する。製品本体はこれから構築する。

| 読む順 | 内容 |
| --- | --- |
| [1　要件](01_requirements.md) | 対象ユーザー、初期範囲と後続作業 |
| [2　設計方針](02_architecture.md) | 責務、入出力と例外 |
| [3　受入試験](03_acceptance.md) | 各段階で何を確認するか |
| [4　最初のCodex依頼](04_first_task.md) | そのまま着手できる初回指示 |
| [5　作業一覧](backlog.csv) | 5件、概算23人日。先行作業と受入条件 |
| [6　連携形式](contracts/README.md) | 仕様候補1.0.0と、[5つの検査事例・1つの編集例](contracts/examples/) |
| [7　テスト入力](fixtures/) | 個人情報を含まない架空の初期データ |

### 独立して着手するための前提

Pはvicugna-document-proof、Sはvicugna-document-studioの作業。Eは利用側の統合作業。初回は他のリポジトリへの接続不要。外部依存は同梱の合成入力と固定応答で差し替えられるようにし、実際の接続と模擬試験を区別する。期間は着手からの相対週で、カレンダー上の期限ではない。

### 入力の点検

リポジトリ直下で `python3 -B 00_input/check_inputs.py` を実行する。Python 3.10以上、標準ライブラリのみ。任意で `jsonschema==4.26.0` を専用環境に用意し、末尾に `--schema` を付ければ契約の構造も点検できる。これは構築入力の検査であり、製品の受入試験には含めない。

### 架空の3資料を使った先行例

[先行デモ](reference/document-check/README.md) はP04以降の参考用。Python環境に `reference/document-check/requirements.txt` の依存を用意し、リポジトリ直下で `python3 -B 00_input/reference/document-check/demo.py` を実行できる。10件の期待判定を含む。デモの終了値、JSON、制約は製品CLIとは別。架空入力専用で、外部から受領した文書を開くのに使わない。
