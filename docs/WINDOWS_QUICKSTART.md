# SURGE をWindowsノートPCで試す

メモを貯めておくと、質問に関係するメモを探し、PCの中で動くLLMが答えます。メモと質問はPCの外に送りません。
開発ツールも管理者権限も要りません。

## 必要なもの

- 64ビット版のWindows 10または11（Intel / AMD）
- メモリ8 GB以上、空き容量 約2.5 GB
- 初回だけインターネット接続（約1.3 GBを取得）

## 始め方

1. `SURGE-windows-x64.zip` を右クリックし、「すべて展開」で好きな場所に展開します。
2. `SURGE` フォルダーの `start.cmd` をダブルクリックします。
   「WindowsによってPCが保護されました」と出たら、「詳細情報」から「実行」を選びます。署名がまだ無いためです。
3. モデルの取得が終わると、そのまま入力できる画面になります。

```
surge-memory add "経費精算の締め日は毎月25日"
surge-memory ask "経費精算はいつまで?"
```

2回目以降も `start.cmd` から始めます。取得済みのモデルは再利用します。

## よく使う命令

| 命令 | 動作 |
|---|---|
| `surge-memory add "メモ"` | メモを1件保存 |
| `surge-memory add --file メモ.txt` | 1行を1件としてまとめて保存（UTF-8） |
| `surge-memory add --date 2026-04-01 "メモ"` | 日付を付けて保存 |
| `surge-memory search "言葉"` | 関係するメモを表示（LLMは使わない） |
| `surge-memory ask "質問"` | メモをもとに回答 |
| `surge-memory doctor` | PCの情報と、足りないものを表示 |
| `surge-memory start` | モデルを先に読み込み、最初の質問を速くする（`start.cmd` が自動で実行） |
| `surge-memory stop` | モデルを止めてメモリを空ける |
| `surge-memory bench` | このPCでの速度とメモリ使用量を測る |

モデルの読み込みには10秒から20秒ほどかかります。モデルは次の質問に備えて動き続けます。10分使わないとメモリを空けるので、その次の質問は少し待ちます。

## 困ったとき

- **モデルを取得できない:** もう一度 `surge-memory setup` を実行すると続きから再開します。社内ネットワークで止められる場合は、画面に出るURLのファイルを別の方法で取得し、画面に出る場所に置いて `surge-memory setup` を実行します。
- **起動できない:** 画面に出る記録ファイルに理由が残ります。会社の管理設定で実行が止められている場合は、管理者への相談が必要です。
- **`llama-server` のセキュリティ警告が出る:** 通信はPCの中だけなので、外部との通信を許可する必要はありません。
- **「保存ファイルが壊れています」と出る:** ファイルは変更されていません。バックアップがあれば戻してください。
- **答えが間違っている:** 小さなモデルなので誤ることがあります。回答の下に出る「参照したメモ」で確かめてください。

## データの場所と削除

すべて `C:\Users\<ユーザー名>\.surge` にあります。メモは `memory.journal` です。バックアップするときは `surge-memory` を使っていない間にこのファイルをコピーします。
メモを1件だけ消す機能はまだありません。やめるときは `surge-memory stop` を実行してから、`.surge` と展開した `SURGE` フォルダーを削除します。

## 別のモデルやサーバーを使う

- 環境変数 `SURGE_CHAT_MODEL` にGGUFファイルの場所を指定すると、回答用のモデルを差し替えられます。
- `--chat-url` と `--embedding-url` で、すでに動いているOpenAI互換サーバーを使えます。
- `SURGE_HOME` でモデルの保存先を、`--store` でメモの保存先を変えられます。

## 使っている部品

| 部品 | 用途 | ライセンス |
|---|---|---|
| [Python](https://www.python.org/) | 実行環境（同梱） | PSF License |
| Microsoft Visual C++ ランタイム | 実行環境（同梱） | Microsoft再頒布条件 |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | モデルの実行 | MIT |
| [Qwen3.5-2B](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF) | 回答 | Apache-2.0 |
| [ruri-v3-30m](https://huggingface.co/cl-nagoya/ruri-v3-30m) | 関係するメモの検索 | Apache-2.0 |
