# 提出版の検査手順と試験結果

## どの規則を使うか

- 未入力印・指定語は 1.0.0 に本文を渡す。
- 確定した ID・金額・日付との比較は 1.1.0-rc.1 を使う。参照元が原稿の表なら `referenceId` と `rowKey` を指定できる。Studio の研修会原稿は登録期限を行 ID ごとに検査する。
- ALPACA-editor が出力した要求文を確定時点の本文と比較する場合は 1.1.0-rc.2 を使う。Editor 形式の HTML・Word の段落・表とテキスト PDF に対応する。原稿の金額が正しいか、正式に受け入れられたかは判定しない。

同じエンジン `0.2.0.dev4` で3種類の依頼を受け付ける。入出力の版は一致させる。旧版への自動変換は行わない。[依頼スキーマ](../vicugna_proof/schemas/CheckRequest.publication.schema.json)と[応答スキーマ](../vicugna_proof/schemas/CheckResult.publication.schema.json)をクライアントと共有する。

## 実行例

[導入手順](../README.md)の仮想環境で、架空の提出ファイルを使う。例の本文はホストが出力前に保持した値を想定する。再検査するファイルの内容から期待値を作ると、流用された旧文を検出できない。確認したいファイルの場所はホストの `--input` 引数でのみ許可する。

```sh
.venv/bin/python - <<'PY' | .venv/bin/vicugna-proof check --stdin --input copy=sample.docx
from hashlib import sha256
import json
from pathlib import Path
from vicugna_proof import PUBLICATION_VERSION
from vicugna_proof.contracts import digest

data = Path("sample.docx").read_bytes()
inputs = [{"documentId": "output", "format": "docx", "inputRef": "copy",
           "sourceSha256": sha256(data).hexdigest()}]
rules = [{"code": "requirement-1", "documentId": "output", "kind": "field-equals",
          "label": "機能要件 1", "type": "exact-text", "layout": "table",
          "expected": "予約者は予約を変更できる。"}]
print(json.dumps({"contractVersion": PUBLICATION_VERSION, "requestId": "test-1",
                  "inputs": inputs, "inputSetSha256": digest(inputs),
                  "rules": rules, "rulesSha256": digest(rules)}))
PY
```

- `expected` は1行、1〜4096文字。全角・半角、空白、結合文字、句読点を変換せずに比較する。空白だけの値は指定できない。1件の依頼で各文書の見出しを重複指定せず、様式は文書単位で統一する。
- `matches` と `findings` は `actual.value` と `actual.location` に本文と位置を持つ。対象見出しが複数ある場合は `unverified` の `candidates` に候補を残す。1項目32候補・各4096文字までで、上限を超えた場合は候補の省略を理由とともに示す。
- `checkedCount` は一致と差異の合計。終了値は一致のみで0、差異で1、依頼不正で2、未検証を含む場合や実行不能で3。指摘要素と未検証が共存した場合も両方を返す。
- ファイルは読込時のバイト列をそのまま SHA-256 の計算と抽出に使う。依頼時点から変化したファイルは `source-changed` になる。結果表示前にホストは出力時の原稿、現在の原稿、選択中の提出物、依頼 ID と規則、実行器の版および終了値を再確認する。別ファイルへの差替えは、対象欄が一致していても紙面の再確認を要する。

## 様式と読取範囲

HTML は Editor 出力の文書型・ヘッダー・書式を照合する。`list` ではタイトル、`dt` と `dd` を段落として数え、`table` では `th` と `td` を2列の表として扱う。位置は Word と同じく1始まり。既知の構造と異なる場合は未検証になる。[Studio の HTML・Word・PDF](studio.md) は別の候補契約で扱う。

| 様式 | Word | PDF |
|---|---|---|
| `list` | タイトル1段落に続き見出しと値が交互に並ぶ。本文段落番号を返す | 見出しに続く字下げした値を抽出する |
| `table` | タイトル1段落の後に2列の表が1つ。第1列が見出し、第2列が値。見出し行を除外せず行番号と列番号を返す | 同じ高さにある左の見出しと右の本文を対応させる |

[再保存した Word 文書](word.md) は、空段落を含む実際の本文段落番号が偶数になることがある。見出しの直後の空の値は次の段落と入れ替えない。[複数ページの PDF](pdf.md) は可視の連番と見出しが連続する場合に限り、同一欄の値をつなぐ。複数ページにまたがる欄にだけ `location.endPage` を追加し、`number` を開始ページとして維持する。候補契約 1.1.0-rc.2 で以前の厳密な応答スキーマを使うクライアントは、この位置を利用する前にスキーマと位置検証処理を更新する。

PDF はページごとにタイトルに続く横書きの文字列を読み取る。値の折返し行は同じ位置で降順に描画されたものを連結する。位置はページ番号と、そのページの先頭を1とした値の最初の抽出行番号。表では同じ高さの見出しと値をそれぞれ1行として数える。実際の組版上の行番号と異なる場合がある。

対応する PDF は ALPACA-editor の組版方式に合わせた限定的なもの。埋込みフォントの Unicode 対応表、描画位置、書字方向、文字サイズ、区切り線などを確認する。画像、塗りつぶし、重なり、非表示文字、読取不能なフォント、想定外の描画命令やレイアウトでは一致を返さない。文字マッピングの正しさやレンダリング結果の完全な保証、画像の OCR は行わない。Word の結合セル、非表示文字、変更履歴にも対応していない。抽出範囲外のヘッダーや注釈を含む全体の紙面確認は必要である。

HTML・Word・PDF の読取は Linux の隔離プロセスで行う。[Windows x64 では WSL 2 を使う](windows.md)。libseccomp による制限または読取に失敗した場合は未検証。上限はファイルごとに入力8 MiB、Word の ZIP 展開合計16 MiB・512項目、PDF 64ページ。各読取器は実時間5秒、CPU 3秒、仮想メモリ384 MiB。CLI は依頼2 MiB、応答4 MiB、16文書・128規則まで。依存の入手と検査の実行は別工程で、検査時に外部サービスを必要としない。

## 旧版 0.2.0.dev2 での開発者試験

Proof は `a71302e` を基に `0.2.0.dev2`、Studio は `c37ae86` の設計入力。Debian 13 x64、Python 3.12.14、jsonschema 4.26.0、defusedxml 0.7.1、pypdf 6.21.4、python-docx 1.2.0 を使用した。

```sh
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pip check
.venv/bin/python -B 00_input/check_inputs.py --schema
.venv/bin/python -B -m unittest discover -v
.venv/bin/python -I -B integration/studio.py ../vicugna-document-studio --proof .venv/bin/vicugna-proof
git diff --exit-code HEAD -- 00_input
```

単体・CLI・隔離試験47件、[Studio 連携試験](../integration/studio.py)9件がすべて成功。失敗・スキップは各0件。依存確認と設計入力点検も成功した。設計原本は変更していない。

| 条件 | 結果 |
|---|---|
| P04-A | [10事例](studio-integration.md#p04の照合結果)すべてを再実行。9項目の一致、見積書第5段落の差異、画像PDF3項目の未検証、基準改訂時の3件の差異を含み期待どおり |
| P04-B | F1は3件一致、F2は4行目の18,000円の差異のみ、F3は4・5行目の2候補で1件未検証 |
| P04-C | Word の行順を入れ替えても ID を特定し、結合セルは未検証。重複候補を隠し得る不規則な原稿の表も未検証 |
| P05-A | 画像のみ、混在、非表示、白文字、代替テキスト、切り抜き、本文と重なる線、異なる様式で誤った一致0件。2様式で折返した本文を復元 |
| P05-B | 同名の Word・PDF を差し替え、旧版の照合結果を拒否。新しい依頼で変更欄と位置を検出。全角数字と空白を保持し、4096文字の本文を照合 |
| P05-C | 許可のないファイル・シンボリックリンク・上限超過・破損・時間切れを未検証とし、隔離後のファイル読書きとソケット作成の拒否を確認 |

[単体試験](../tests/test_publication.py)は python-docx、既存の架空 PDF の埋込みフォントと pypdf で試験資料を組み立てる。別途、ALPACA-editor が生成した縦並び・表の DOCX と PDF の合成提出物4ファイルを実 CLI に渡し、複数行に折り返した日本語を含む各3欄の一致を確認した。上記9件は Proof 側の試験ホストによるものであり、Studio および Editor の画面試験とは別に集計する。Windows・Ubuntu 実機、Microsoft Word の操作、独立した紙面確認と正式受入は今回の結果に含めていない。
