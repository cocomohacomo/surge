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

