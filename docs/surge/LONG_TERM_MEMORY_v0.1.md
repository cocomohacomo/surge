# 小規模LLMの長期記憶 v0.1

メモをSURGEに保存し、質問に関連する数件だけをローカルLLMに渡して答えさせます。メモが増えても、LLMに渡す量は変わりません。

```
surge-memory add  →  SURGEのジャーナル（再起動後も残る）
surge-memory ask  →  関連する3件を検索  →  ローカルLLMが答える
```

## 準備

SURGE Coreと `llama-server`（llama.cpp）が必要です。モデルは次の2つを使います。

| 役割 | モデル |
| --- | --- |
| 検索 | `keisuke-miyako/ruri-v3-30m-gguf-q8_0`（`cl-nagoya/ruri-v3-30m` の8ビット量子化版。第三者が変換） |
| 回答 | `unsloth/Qwen3.5-2B-GGUF` の `Qwen3.5-2B-Q4_K_M.gguf` |

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build --target surge_core
pip install -e .

llama-server -m <ruriのgguf> --port 8081 --embeddings --pooling mean -c 2048 -b 2048 -ub 2048
llama-server -m Qwen3.5-2B-Q4_K_M.gguf --port 8080 --jinja -np 1 -c 4096 --cache-ram 0 --ctx-checkpoints 1
```

`-c`、`--cache-ram 0`、`--ctx-checkpoints 1` は必ず指定してください。後の2つを省略すると、Qwen3.5-2Bで最大約6.3GBまで増えることをCIで確認しています。指定時は約2.0GBでした。

## 使い方

```bash
surge-memory add "移転先は品川のビルに決まった。"
surge-memory add --file notes.txt --date 2026-12-01   # 1行に1件
surge-memory search "引っ越し先"
surge-memory ask "本社の移転先はどこ？"
```

保存先は `~/.surge/memory.journal` です。`--store` で変えられます。`search` と `ask` に `--lexical` を付けると、検索用サーバーなしで、文字の一致だけで探します。

Pythonからは `LongTermMemory`、`EmbeddingIndex`、`answer`（`surge_adapter/long_term_memory.py`）を使います。

## 仕組みと制限

- 1件のメモは `EVIDENCE` ノード `record/<日付>/<ハッシュ>` です。同じ日付と本文のメモは1件にまとまります。
- 埋め込みのベクトルは `<保存先>.vectors.sqlite` に置くキャッシュです。消しても次の検索で作り直します。
- `ask` は参照したメモも表示します。答えがメモに基づくかを確かめられます。
- 1回の呼び出しで答えるため、複数のメモをたどる質問や、件数や合計の集計には向きません。
- 保存したメモを削除する機能はまだありません。ジャーナルは暗号化されません。
