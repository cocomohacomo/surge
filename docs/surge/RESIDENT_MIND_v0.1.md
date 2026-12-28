# Resident Mind v0.1

Keeps a small local model thinking for as long as it runs. A question or a new
record takes over at once, and the idle time in between is spent on questions
that are likely to come. Built on the [Thought Loop](THOUGHT_LOOP_v0.1.md).

```
idle ──► next likely question ──► one short model call at a time ──► keep the answer
  ▲                                        │ question or record arrives
  └── answer it ◄── drop the running call ◄┘
```

```python
from surge_adapter.resident_mind import InterruptibleChatModel, ResidentMind

with ResidentMind("memory.sgj", InterruptibleChatModel("http://127.0.0.1:8080"), load=0.5) as mind:
    mind.remember([{"date": "2026-04-03", "text": "「倉庫」の納期は8月2日に決まった。"}]).result()
    print(mind.ask("「倉庫」の納期は?").result()["answer"])
```

`python -m surge_adapter.resident_mind memory.sgj` does the same in a terminal.

## While nothing is asked

- **What to think about.** Every question asked becomes an interest: its wording,
  with the project or person exchanged for the others found in the records.
  The latest interest comes first, and so do subjects near the last question.
  Nothing is prepared before the first question.
- **How.** Exactly as if somebody had asked, with the same loop. A prepared
  answer is as good as one worked out on the spot, not better. It is there sooner.
- **Keeping it true.** An answer remembers which records name the subjects it went
  through. When a new record names one of them, it no longer counts and is worked out again.
- **Resting.** With every likely question answered the mind makes no model calls
  until something happens. `load` limits the share of time spent thinking. On
  battery it does not think ahead.

## When a question comes

The running call is cut off by closing its connection, and the thought goes on
later from the call it had reached. A prepared question takes one
call to recognize, or none when it is worded as before. Anything else gets the
full attention of the loop, which now also thinks again when it is about to give up or to
trust the wrong record:

- **Nothing found.** It goes through somebody the question mentions in passing,
  then asks again in up to three other wordings.
- **Records disagree.** The one that would decide is checked: who fixed something
  is not who is in charge of it.
- **Counting.** When the model and the plain word disagree on whether a record
  reports the thing, the model is asked once more.

These extra calls are made only in those cases.

## Under 1 GiB

`python -m surge_adapter.trim_vocabulary model.gguf small.gguf` takes the rows of
languages other than Japanese and common English out of a GGUF file. The
remaining weights are unchanged and Japanese text is split into the same tokens.
Of the 248,320 tokens of Qwen3.5-2B, 55,360 stay. Text in other languages can no
longer be read or written.

```
llama-server -m small.gguf -c 2048 -np 1 --jinja --cache-ram 0 --ctx-checkpoints 2 --no-repack -b 128 -ub 128
```

## Results

Being measured.

## What did not help

All on tuning questions with the 2B model.

- **Settling every fact in advance** (read all records, note who, what and which
  value, then answer from the notes): 34 of 42 against 37 without, and 79 minutes for 398 records.
- **Adding such notes to the records** while answering, or using them only when nothing was
  found: at best one more right answer of 42, at worst seven fewer. The model invents dates and mixes up subjects
  when it chooses what to write down.
- **Checking dates and amounts** when records disagree: the model turns down good records.
- **Smaller models.** Before the changes to the loop, with 84 questions, Qwen3.5-2B
  IQ4_XS (trimmed) had 68 right. Under 1 GiB, Ternary-Bonsai-2-2B had 55, Qwen3.5-0.8B
  52 (Q8) and 38 (Q4, trimmed), LFM2.5-1.2B-JP 50.
- **Fewer checkpoints** in llama-server save about 38 MiB and take about 2.5 times as long.

## Limits

- All records and questions are synthetic, and written by the same author as the loop.
- Idle time makes answers quicker, not better. What improves them is the second look.
- Interests carry over only between subjects written in 「」 or people with さん, 様 or 氏,
  and only for questions about one of them.
- Thoughts and their steps are kept in the journal, which grows with them. Nothing is removed yet.
- Not measured on a laptop: battery, heat, Windows working set.
- 1 GiB is 1,024 MiB. The total is slightly over one decimal gigabyte.

## Measuring it

`tools/benchmark_resident_mind.py model.gguf out.json --split dev2 --idle 90` asks
the same questions with and without idle time in between and samples memory.
`tools/measure_server_memory.py` compares server settings. `dev2` and `test2` were used
for tuning. `test3` (`tools/resident_corpus.py`) was run once, after the last change.
