# Windows で Word・PDF・HTML を照合する

Windows の Proof CLI から、既定の WSL 2 ディストリビューションにある隔離環境で DOCX、テキスト PDF、対応する Editor・Studio 出力の HTML を読み取ります。Word や Acrobat のインストールは不要です。テキストと Markdown の読み取りは Windows 側で完結します。

ALPACA-editor 0.2.0-rc.6 は Windows 用の Python と Proof を同梱しています。スタートメニューの環境診断、または `.\start-proof.cmd --diagnose` で状態を確認できます。編集とテキスト検査は WSL がなくても使えます。WSL 2 の事前確認に失敗した場合、外部資料の Word・PDF・HTML の Proof 照合は未検証となります。`.\start-proof.cmd --check-basic` で基本機能を試せます。

統合版は、通常の自己試験に加えて `.\start-proof.cmd --check-word` でデスクトップ版 Microsoft Word を使う任意の再保存試験を提供します。この操作だけは Word が必要です。ログイン中の利用者の権限で、組織の PowerShell 実行ポリシーが許可する環境で実施します。新規の合成 DOCX 8件を別コピーに保存し、元データの不変、指定値と差異の位置を調べます。正常終了は終了コード 0 と PASS 8件で確認します。

## 初回の準備

- Windows 11 x64、Windows 版 CPython 3.12 x64、WSL 2 を使用します。推奨ゲストは Ubuntu 24.04 x64 です。組織で信頼する、初回起動とユーザーの作成を済ませたディストリビューションを使用してください。
- ゲストに `/usr/bin/python3.12`、`libseccomp.so.2`、`/proc/self/fd`、`memfd_create` が必要です。カーネルリリース名に `WSL2` が含まれる環境を確認対象とします。Ubuntu のパッケージ名は `python3.12`、`libseccomp2` です。ゲストへの Proof や pip パッケージの導入は不要です。
- WSL とディストリビューションは文書照合を使う場合に用意します。Proof の単独利用では Windows 版 Python も別途必要です。オフライン環境では配布前に準備してください。Proof は OS の機能や既定のディストリビューションを変更しません。
- 実行ユーザーの `TEMP` と文書の置き場所には固定ローカルディスクの通常のディレクトリを使います。UNC、ネットワークドライブ、ジャンクションやシンボリックリンク、再解析ポイントを含む同期フォルダーには対応しません。

PowerShell で既定のディストリビューション（`*` 印）がバージョン 2 であることを確認します。ほかの用途にも使う既定環境を切り替える際は、ほかの WSL 利用アプリへの影響を確認してください。

```powershell
wsl.exe --list --verbose
wsl.exe --cd / --exec /usr/bin/uname -r
wsl.exe --cd / --exec /usr/bin/python3.12 --version
```

ALPACA-editor の統合配布版では、展開先で `.\start-proof.cmd --check` を実行すると、同梱環境で下記の 2 つの確認と Editor の自己試験を行います。Proof のソースから単独で開発する場合だけ、リポジトリの直下で次のコマンドを実行します。通常の pip インストールにはパッケージの取得先が必要です。

```powershell
py -3.12 -I -B -m venv .proof-env
.\.proof-env\Scripts\python.exe -I -B -m pip install .
```

## 動作確認

次の例は Proof 単体のディレクトリ構成です。配布版では同梱された各スクリプトを使います。

```powershell
.\.proof-env\Scripts\python.exe -I -B .\scripts\setup-reader-wsl.py
.\.proof-env\Scripts\python.exe -I -B .\tests\windows_smoke.py
```

1. 最初のコマンドでゲストを起動し、配布物と依存パッケージの読み込み、隔離後のファイルの読み書きとソケット作成の拒否を確認します。`Isolation checks passed.` の表示と終了値 0 が成功の目印です。WSL が停止中の場合は起動に時間がかかります。
2. 次のコマンドは、日本語と空白を含む名前の合成 DOCX と PDF を一時フォルダーに作成します。各形式で一致（終了値 0）、差異（1）、照合前の差し替え（3）、破損（3）を CLI 経由で確認します。両形式の `passed` とスクリプト自体の終了値 0 を確認します。

実機試験では OS、`wsl.exe --version`、`wsl.exe --list --verbose`、Python の版、上記 2 コマンドの終了値を記録してください。Linux の CPython 3.12 での `python -B -m unittest tests.test_windows` は Windows API と WSL の起動部分を模擬し、ゲスト側のメモリ上の読み取りと seccomp を実行します。実機で確認する項目には Windows のファイルハンドル、WSL の起動、標準入出力のバイナリ転送があります。

## 診断の判定

`scripts/setup-reader-wsl.py --json` は文書を受け取らず、`engineVersion` と `reader` を返します。`ready` かつ終了コード 0 の場合のみ隔離機能を使用します。`unsupported-host` は Windows x64 の Python 3.12、`missing-wsl` は WSL の導入、`reader-timeout` はゲスト起動、`reader-unavailable` は既定ディストリビューションと上記の依存を確認してください。エラー時は終了コード 1 です。端末固有のパスや例外本文は返しません。

## 入力と隔離の範囲

- ホストが `--input 識別子=絶対パス` で明示的に許可した文書だけを Windows 側で開きます。例は `--input "quote=C:\Proof Files\見積書.docx"` です。依頼 JSON の `inputRef` に指定する値は `quote` です。相対パス、`..`、デバイス名、代替データストリーム、通常ファイル以外は拒否します。
- 祖先ディレクトリと文書をハンドルで保持し、再解析ポイントと解決後のパスを検査します。読み取り上限は 8 MiB です。依頼の SHA-256 と一致した同じバイト列を読み取ります。
- システムディレクトリの `wsl.exe` からゲストの Python を `-I -S -B` で直接起動します。シェル、利用者の起動スクリプト、ゲストの追加パッケージは使用しません。ゲストの OS・標準ライブラリ・システムライブラリと Windows に導入した Proof は信頼の前提です。
- Windows 側で固定した pypdf と defusedxml の版と Python ソースの SHA-256 を確認します。両ライブラリと Proof の読み取り処理をまとめたアーカイブに、許可された文書のバイト列を続けて標準入力から渡します。文書パス、規則、期待値はゲストに渡しません。アーカイブはゲスト側でも SHA-256 を確認し、メモリ上で読み込みます。ゲストにファイルは作成しません。
- 文書の解析前に seccomp を有効にし、ファイルのオープン、ソケットの作成、別プログラムの実行を拒否します。解析プロセスの仮想メモリは 384 MiB、CPU 時間は 3 秒、ゲストの処理時間は 5 秒です。Windows 側ではゲスト起動を含む通常の読み取りを 1 文書 8 秒、事前確認を 30 秒に制限します。

`input-unavailable` の場合はファイルと一時フォルダーの場所、`source-changed` の場合は出力時点と現在の内容を確認してください。`isolation-unavailable`、`reader-failed`、`reader-timeout` の場合は同じ Windows ユーザーで事前確認を再実行します。WSL 1、未対応のカーネル、ゲストの起動失敗、隔離失敗時はその文書を未検証として扱います。隔離を外して読み取りを続ける経路はありません。
