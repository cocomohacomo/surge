# 小規模LLMの長期記憶 v0.1

メモをSURGEに保存し、質問に関連する数件だけをローカルLLMに渡して答えさせます。メモが増えても、LLMに渡す量は変わりません。

```
surge-memory add  →  SURGEのジャーナル（再起動後も残る）
surge-memory ask  →  関連する3件を検索  →  ローカルLLMが答える
```

## 準備

SURGE Coreと `llama-server`（llama.cpp）が必要です。検索用と回答用のモデルを1つずつ使います。

| 役割 | モデル |
| --- | --- |
| 検索 | `keisuke-miyako/ruri-v3-30m-gguf-q8_0`（`cl-nagoya/ruri-v3-30m` の8ビット量子化版。第三者が変換） |
| 回答（メモリ16GB以上） | `unsloth/Qwen3.5-4B-GGUF` の `Qwen3.5-4B-Q4_K_M.gguf` |
| 回答（メモリ8GB） | `unsloth/Qwen3.5-2B-GGUF` の `Qwen3.5-2B-Q4_K_M.gguf` |

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build --target surge_core
pip install -e .

llama-server -m <ruriのgguf> --port 8081 --embeddings --pooling mean -c 2048 -b 2048 -ub 2048
llama-server -m <回答用のgguf> --port 8080 --jinja -np 1 -c 4096 --cache-ram 0 --ctx-checkpoints 2 --no-repack
```

`-c`、`--cache-ram 0`、`--ctx-checkpoints 2`、`--no-repack` は、メモリを抑えるために必要です。`--cache-ram` と `--ctx-checkpoints` を指定しないと、Qwen3.5-2Bで最大約6.3GBまで増えることをCIで確認しています。`--no-repack` は重みの複製を作らない指定で、WindowsのCIでは、最大作業セットが4Bで3,067MiB、2Bで1,482MiBになりました。`--ctx-checkpoints` を1にすると、毎回指示を読み直して約2倍遅くなります。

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
- LLMには日付を渡しません。小さいモデルは、締め切りを聞かれたときに、メモを書いた日を答えることがあるためです。「いつ書いたか」は、表示されるメモの日付で確かめてください。
- 根拠のメモにない数字が答えに入っていたら、その答えは採用せず「見つからない」とします。メモに漢数字があるときは、この確認をしません。
- 1回の呼び出しで答えるため、複数のメモをたどる質問や、件数や合計の集計には向きません。
- 保存したメモを削除する機能はまだありません。ジャーナルは暗号化されません。

## 測定結果

調整に使っていない48問（答えのある質問24問、ない質問24問）を、172件のメモに対して1回だけ測りました（2026-12-27、GitHub ActionsのLinux、4スレッド、`--no-repack` なし）。

| 回答用モデル | 正解 | 95%信頼区間 | 誤った答え | 見つからないと回答 | 1問の中央値 | 最大メモリ（RSS） |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen3.5-4B | 47/48 | 89〜100% | 1 | 0 | 5.8秒 | 4,369 MiB |
| Qwen3.5-2B | 39/48 | 68〜90% | 1 | 8 | 2.4秒 | 1,981 MiB |

答えのない質問24問は、どちらも全問「見つからない」と答えました。2Bが答えられなかった8問でも、正しいメモは上位3件に表示されます。

検索では、答えのある24問すべてで正しいメモが上位3件に入りました。文字の一致だけ（BM25）では9問でした。検索用モデルのメモリは86MiB、1回の検索は約0.01秒です。

メモと質問はClaudeが書いた短い合成データで、第三者の確認は受けていません。実際のメモや長い文章での精度は、まだ分かりません。再測定は `tools/evaluate_memory_answers.py` で行えます。

### 2Bの答えの揺れ

同じ183問を、正順と逆順で1回ずつ流しました（2026-12-27、GitHub Actions、調整に使った質問を含む）。llama-serverは直前の指示の計算を再利用するため、直前の質問によって答えが変わることがあります。

| 起動指定 | 正解（正順 / 逆順） | 誤った答え（正順 / 逆順） | 順番で結果の区分が変わった質問 |
| --- | --- | --- | --- |
| `--no-repack` あり | 143 / 141 | 11 / 13 | 9 |
| `--no-repack` なし | 139 / 139 | 11 / 12 | 4 |

`--no-repack` で正解数が下がる傾向はありませんでした。順番による変化は多めでしたが、1回ずつの測定なので、差があるとは言い切れません。

メモにない数字で答えを捨てたときに1回だけ聞き直す方法も試しました。4回の測定で延べ12件を聞き直し、結果が良くなった質問も悪くなった質問もなかったため、入れていません。測定は `tools/measure_answer_stability.py` で再現できます。
