# Thought Loop v0.1

Lets a local LLM with a short context answer questions over records that do not
fit in it. The code owns the loop, the model makes narrow choices, and SURGE
holds everything in between.

## One question

1. **Classify.** One call names the subject, whether the question goes through
   somebody unnamed ("the lead's extension"), what the answer looks like (a
   person, a date, an amount ...), and what to do with the values: latest,
   first, count, sum or list.
2. **Read.** The best-ranked records that name the subject are read one per call.
   The model copies the answer out of the record or says there is none. A value
   that is not literally in the record, or does not look like the kind of answer
   asked for, is dropped.
3. **Write back.** Each value becomes a CLAIM that references its EVIDENCE. For
   the latest value, the newest CLAIM SUPERSEDES the older ones.
4. **Continue.** If the question had a detour, the value just found becomes the
   subject of the next step.
5. **Answer.** Latest and first come from the claims, counts and sums from code.
   Only open-ended lists are worded by the model.

Every step is journaled. A run interrupted by a crash continues with the first
unfinished step, and the same question over the same records returns the stored
answer with no model call. Adding a record starts a fresh run.

```python
from surge_adapter.semantic_core_bridge import SemanticCoreBridge
from surge_adapter.thought_loop import LocalChatModel, ThoughtLoop
from surge_adapter.thought_memory import ThoughtMemory

with SemanticCoreBridge("memory.sgj") as core:
    memory = ThoughtMemory(core)
    memory.add_records([{"date": "2026-04-03", "text": "「倉庫」の納期は8月2日に決まった。"}])
    print(ThoughtLoop(LocalChatModel("http://127.0.0.1:8080"), memory).run("「倉庫」の納期は?"))
```

Start `llama-server` with an explicit context size and limited caches, or a 2B
model can take over 6 GB:
`llama-server -m model.gguf -c 4096 -np 1 --jinja --cache-ram 0 --ctx-checkpoints 2 --no-repack`.

## Limits

- At most one detour per question.
- Latest means latest by record date. Of records with the same date, the order is arbitrary.
- For a single value only the 12 best-ranked records are read, so a newer record can
  be missed when many records match equally well.
- When any record names the subject, records that only allude to it are not read.
- Search is by shared characters. Any index with `add(key, text)` and `rank(query)` can replace it.

## Measuring it

`tools/benchmark_thought_loop.py` compares the loop with the newest records only,
one-call search, and the whole record set in one long prompt, using the same
model. `loop_plain` runs the same steps but lets the model settle the answer.
Records and questions are synthetic. `dev` and `dev2` were used for tuning, and
`test` was run once with the first version (a4d2946). `test2` is kept unseen for
the second version.
