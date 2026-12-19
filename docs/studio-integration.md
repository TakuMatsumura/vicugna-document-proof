# StudioとProofの連携試験報告

**判定はリリース保留（No-Go）です。** GitHubのStudioが提供する契約1.0.0の入力と検証プログラムを使って、ローカルで構築したProof CLIとの間で依頼・応答を検証しました。Studioアプリからの起動とWord出力後の再検査は未実施です。

## 対象と前提

| 対象 | 確認した内容 |
| --- | --- |
| [Studioのmain](https://github.com/TakuMatsumura/vicugna-document-studio/tree/73a348a64611aebc2acb2f18a9a4067c24f97bb9) | 73a348a。合成原稿、契約一式、入力検証プログラムを使用 |
| [Proofのmain](https://github.com/TakuMatsumura/vicugna-document-proof/tree/bebd828078efe0a84886c8d1833876acf8690489) | bebd828。ここに今回のローカル変更を適用した開発版 0.1.0.dev0 を使用 |
| 環境 | Debian GNU/Linux 13、Python 3.12.14、jsonschema 4.26.0（MIT）、GitHub CLI 2.46.0 |
| 実行方法 | ローカルの別プロセスで `vicugna-proof check --stdin` を起動。入力は両リポジトリの合成データのみ |

確認時点で両リポジトリのブランチはmainのみでした。タグ、PR、リリース、Actions成果物にアプリ実装は見つかりませんでした。前回の未コミット実装と連携用ZIPは現在の環境から取得できなかったため、今回は契約1.0.0と文字列検査に必要な範囲を再実装しました。以前の0.2.1や契約1.2.0の動作と互換性は未確認です。GitHubへの書き込みはありません。

## 手順と結果

両方の `00_input/check_inputs.py --schema` が成功しました。これらは入力点検です。製品試験の合格数には含めていません。両方の `00_input` に変更はありません。

| 試験 | 結果 |
| --- | --- |
| Proofの自動試験 | 23件成功、失敗0。P01の構造・意味検証、P02のT1/T2とLF・CRLF、原稿保全、版の照合、異常応答など |
| Studioとの契約・プロセス試験 | 8件成功、失敗0。以下の相互検証、障害注入、照合位置、遅延応答を含む |
| Studio本体でのS05-A/B、S06-A/B | 未実施。GitHubの対象版に製品の起動、画面、Word出力、Proof呼出箇所がないため |

両製品の契約ディレクトリ全18ファイルはバイト一致しました。4スキーマの構造を確認し、片方の12例を他方のスキーマで両方向に検証しました。各例の契約版を未知の値に変更すると、すべて拒否されました。

| Studioの例 | 実測と期待値の照合 | 方法 |
| --- | --- | --- |
| clean | 指摘なし、終了0 | 実CLI |
| findings | 1件、UTF-8位置 [12, 27)、終了1 | 実CLI |
| failed | 規則ハッシュ不一致、検査0件、終了2 | 実CLI |
| unverified | 1件の指摘とPDFの未検証1件を保持、終了3 | 実CLI。参照先のPDF解析は行わない |
| unavailable | 実行不能、検査0件、終了3 | 検査関数に障害を注入。同じ正常な依頼を稼働中の実CLIに渡すと指摘あり、終了1 |

固定例の `engineVersion` は模擬値です。この項目だけを実行した版に置き換えて応答全体を比較しました。別途、Studioの `check_inputs.py` と入力資料を一時領域に複製し、期待応答をコピーせずに上の5応答を渡しました。検証プログラムは全件を受理しました。応答の依頼IDを別の値にすると拒否しました。実行ファイルが存在しない場合は起動エラーとなり、有効な応答はありません。

研修会の原稿ではEVT-07の期限がUTF-8の半開区間 [148, 164)、EVT-08が [191, 207) でした。4月10日の出現箇所は編集前の2件から変更後のEVT-08だけになりました。外部版に含まれる4月18日を文字列規則で検出したのはEVT-07だけです。依頼IDを同じに保ち、外部版の検査後に編集版の指摘なしを渡すと、入力ハッシュの差で拒否しました。ここで使った外部版はMarkdownの合成データです。

## 検出した問題と対処

- 契約1.0.0のCheckRequestはDOCX・PDFで `text` と `inputRef` を同時に指定しても構造検証を通過します。Proofの意味検証で `ambiguous-input` として拒否しました。再試験で両形式とも終了2になりました。
- CheckResultの構造だけでは、失敗時に検査済み件数が正である応答や、異なる依頼の応答を排除できません。失敗時の件数・診断、依頼ID、版、指紋、検査器、終了値を照合しています。再試験で矛盾した応答は拒否されました。
- 設計原本は `00_input/contracts` です。実行時は `vicugna_proof/schemas` にある検査用2スキーマの複製を読み、テストでバイト一致を確認します。今後の仕様候補では参照指定時の本文禁止と失敗時の件数・配列制約をスキーマにも明記するのが最小の変更案です。
- 今回のCLIは入力2 MiB、出力4 MiB、組合せ1万、走査量64 MiB、指摘1万までを目安に上限を設けています。上限超過を指摘なしとして返しません。参照入力の実体は開かず、未検証として扱います。

## 再現方法

2つのリポジトリを兄弟ディレクトリに置きます。Proofには今回のローカル変更が必要です。新しい環境ではProofの上記コミットに同梱パッチを適用します。適用済みの作業領域ではそのまま以下を実行します。

```sh
cd vicugna-document-proof
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/python -B 00_input/check_inputs.py --schema
.venv/bin/python -B ../vicugna-document-studio/00_input/check_inputs.py --schema
.venv/bin/python -B -m unittest discover -v
.venv/bin/python -B integration/studio.py ../vicugna-document-studio --proof .venv/bin/vicugna-proof
git diff --exit-code HEAD -- 00_input
git -C ../vicugna-document-studio diff --exit-code HEAD -- 00_input
```

入力検証プログラムのSHA-256が今回確認した内容から変わった場合、連携試験は実行前に停止します。新しい版の内容と契約の変更を確認してから更新してください。

## リリースに向けた残作業

1. 実装済みのStudioとProofのコミットを取得し、単体アプリからの実行を確認します。1.0.0では規則は文字列検査2種だけで、行IDによる欄の対応やWord表の座標を表現できません。実装が対応する共通契約を確認します。
2. S05の2様式×3形式の出力を検査し、S06-AでWord側だけを4月18日に変更して、元原稿と出力の両位置、他行と原稿の保全を確認します。S06-Bで検査器停止、旧版後着、画像のみのページを区別し、誤った合格表示が0件かを確認します。
3. Proofの欄別比較・PDF・隔離（P04〜P05）と実アプリの画面、Windows・Ubuntu、日本語IME、実際のWord表示を確認して判定を更新します。
