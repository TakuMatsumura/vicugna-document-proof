# Vicugna document proof

日本語の原稿や提出書類をローカルで検査するCLIです。指定語の出現位置を探し、原稿や確定値と提出書類の欄を照合します。原稿への書き戻しは行いません。

| 契約 | 検査対象 | 応答 |
| --- | --- | --- |
| 1.0.0 | 本文を渡したMarkdown・テキストの未入力印と指定語 | 指摘位置と未検証の文書 |
| 1.1.0-rc.1（候補） | ID・整数円・暦日。Markdown、テキスト、対応様式のHTML・DOCX・テキストPDF | 一致・差異・未検証と、対象および参照元の根拠位置 |
| 1.1.0-rc.2（候補） | 提出用の2列の表・縦並びの HTML・DOCX・テキスト PDF | 見出しごとの本文の完全一致、差異、未検証と位置 |

Proof 0.2.0.dev4 は3種類の契約を扱います。Studio の登録期限照合は 1.1.0-rc.1、ALPACA-editor の提出版の本文照合は 1.1.0-rc.2 を使用します。依頼内容に合わせて版を明示してください。[Studio の6様式と試験結果](docs/studio.md)と[Editor の提出版の検査手順](docs/publication.md)を参照してください。

[再保存した Word 文書](docs/word.md)の分割文字列や空段落、[複数ページの PDF](docs/pdf.md) の折り返しや継続行に対応しました。位置や書式を確かめられない場合は未検証を返します。Microsoft Word 本体の再保存試験は Windows 実機での確認が残っています。

## インストールと検査

Windows 11 x64 では Windows 版 CPython 3.12 x64 と WSL 2 の既定環境を使います。[Windows の準備と自己試験](docs/windows.md)を確認してください。

Linux では Python 3.10 以上を使用します。HTML・DOCX・PDF を読み取るにはシステムの `libseccomp.so.2` が必要です。Debian・Ubuntuではパッケージ名は `libseccomp2` です。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/vicugna-proof check --stdin < 00_input/contracts/examples/clean.request.json
```

1プロセスにUTF-8のCheckRequestを1件渡します。標準出力はCheckResultを1件、処理できないJSONや構造のエラーは標準エラーに返します。

| 終了値 | 意味 |
| --- | --- |
| 0 | 指定範囲を検査し、指摘なし |
| 1 | 指摘あり |
| 2 | 依頼が不正 |
| 3 | 実行不能、または一部が未検証。ほかの欄の指摘も保持 |

## ID・金額・日付の欄別照合（1.1.0-rc.1）

同梱の架空の見積書を使い、本文の税込金額を330万円と照合します。以下の例では第5段落の300万円に差異があるため、終了値は1です。

```sh
.venv/bin/python - <<'PY' | .venv/bin/vicugna-proof check --stdin --input quote=00_input/reference/document-check/fixtures/edited.docx
from hashlib import sha256
import json
from pathlib import Path
from vicugna_proof import FIELD_VERSION
from vicugna_proof.contracts import digest

data = Path("00_input/reference/document-check/fixtures/edited.docx").read_bytes()
inputs = [{"documentId": "見積書", "format": "docx", "inputRef": "quote",
           "sourceSha256": sha256(data).hexdigest()}]
rules = [{"code": "amount", "kind": "field-equals", "documentId": "見積書",
          "label": "お見積金額（税込）", "type": "integer-yen", "expected": "330万円"}]
print(json.dumps({"contractVersion": FIELD_VERSION, "requestId": "example-1",
                  "inputs": inputs, "rules": rules,
                  "inputSetSha256": digest(inputs), "rulesSha256": digest(rules)}))
PY
```

`inputRef` は識別子です。ホストが検査を許可したファイルだけを、コマンドラインで `--input 識別子=パス` として個別に指定します。本文中のパスやURLはたどりません。シンボリックリンク、親ディレクトリを示す `..`、通常ファイル以外は使用できません。読み込んだ生バイトのSHA-256が依頼と異なると、対象は未検証になります。

規則では次の項目を使います。

- `documentId` で対象、`label` で欄名、`type` で `identifier`、`integer-yen`、`date` のいずれかを指定します。規則ごとに一意な `code` を付けます。
- 独立した確定値は `expected` に文字列で指定します。原稿との転記照合では代わりに入力内の別文書を `referenceId` に指定します。同じ欄名・行条件で原稿の根拠も返します。
- 表では `"rowKey": {"label": "ID", "value": "EVT-07"}` のように行を指定できます。行順に依存しません。指定欄の欠落、複数候補、曖昧な値、結合セルは未検証です。
- IDは数字の全角・半角だけを揃え、先頭のゼロを保持します。円金額は整数円と整数万円を扱います。日付は実在する年月日を和文、ハイフン、スラッシュ表記から比較します。

[依頼スキーマ](vicugna_proof/schemas/CheckRequest.fields.schema.json)と[応答スキーマ](vicugna_proof/schemas/CheckResult.fields.schema.json)が候補版の定義です。位置は原稿でUTF-8バイトの半開区間、HTML・Wordで段落または表・行・列、PDFでページ・抽出行を返します。バイト位置は0始まり、各番号は1始まりです。

## 提出版の本文照合（1.1.0-rc.2）

原稿で確定した一欄ごとに、出力ファイルの見出しとその欄の本文を対応付けます。規則で `type` に `exact-text`、`layout` に `list` または `table`、`expected` に出力時点の本文を指定します。桁、幅、句読点や空白も比較します。見出しの重複、画像、未対応の組版は未検証です。

[依頼スキーマ](vicugna_proof/schemas/CheckRequest.publication.schema.json) ・ [応答スキーマ](vicugna_proof/schemas/CheckResult.publication.schema.json) ・ [実行例と制限](docs/publication.md)

## 応答を表示する前に

応答到着時点の原稿・出力・規則から `current_request` を再構成し、ホストが使う検査器の版と実際の終了値を照合します。

```python
from vicugna_proof.contracts import validate_schema, validate_request, validate_current

validate_schema("CheckRequest", request)  # 構造
validate_request(request)                # 指紋、重複ID、規則の参照関係
validate_current(current_request, result, engine_version=expected_engine, exit_code=process_code)
```

不整合時は `ContractError` が発生します。起動失敗、タイムアウト、応答欠落、不正応答を合格として表示しないでください。`validate_result(request, result)` は依頼と応答の組から期待終了値を返します。検証関数は外部ファイルを読み直さないため、ファイルの現行版の確認は呼び出し元で行います。

## 開発とテスト

```sh
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -B -m unittest discover -v
.venv/bin/python -B integration/studio.py ../vicugna-document-studio --proof .venv/bin/vicugna-proof
```

最後の連携試験のみStudioのチェックアウトが必要です。データと期待値は[設計原本](00_input/README.md)で管理しています。1.0.0の検査用2スキーマは実行時のために複製し、テストでバイト一致を検証します。

[MIT License](LICENSE)　依存はjsonschema（MIT）、pypdf（BSD-3-Clause）、defusedxml（PSFL）、Linuxのlibseccomp（LGPL-2.1）、テスト用のpython-docx（MIT）です。Pythonパッケージの版は[pyproject.toml](pyproject.toml)に固定しています。
