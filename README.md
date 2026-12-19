# Vicugna document proof

日本語の原稿や提出書類をローカルで検査し、指摘箇所・根拠・未検証を返す汎用CLI。

この作業版は契約1.0.0の検証と、UTF-8で渡されたMarkdown・テキストの文字列検査に対応します。Studioとの試験範囲と未実施項目は[連携試験報告](docs/studio-integration.md)にまとめています。

- [構築インプットの目次](00_input/README.md)
- [最初の実装依頼 P01](00_input/04_first_task.md)
- [開発作業 5件](00_input/backlog.csv)
- [連携仕様とサンプル](00_input/contracts/README.md)

## ローカルでの確認

Python 3.10以上を使用します。パッケージの導入後はオフラインで実行できます。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -B -m unittest discover -v
.venv/bin/vicugna-proof check --stdin < 00_input/contracts/examples/clean.request.json
```

標準入力はUTF-8のCheckRequestを1件、標準出力はCheckResultを1件とします。JSONや構造が壊れている場合は標準エラーに短い理由を返します。終了値は0が指摘なし、1が指摘あり、2が不正な依頼、3が実行不能または未検証です。未検証があれば指摘も保持して3を返します。入力参照 `inputRef` をファイルパスとして解決する機能はありません。

依頼と応答の読み取り専用検証には次の関数を使えます。入力はJSONを復号した値です。

```python
from vicugna_proof.contracts import validate_schema, validate_request, validate_current

validate_schema("CheckRequest", request)  # 構造のみ
validate_request(request)                # ハッシュや重複IDも確認
validate_current(current_request, result, engine_version=expected_engine, exit_code=process_code)
```

不整合の場合は `ContractError` が発生します。呼出側は応答受領時の原稿・参照元・規則から `current_request` を組み立て、使用予定の検査器の版を独立して指定します。入力依頼と応答の組の検証だけなら `validate_result(request, result)` で期待終了値を取得できます。タイムアウト、起動失敗、JSON欠落、不正応答は合格扱いにできません。

## ライセンス

[MIT License](LICENSE)
