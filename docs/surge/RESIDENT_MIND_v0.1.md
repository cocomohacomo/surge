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

## Under one gigabyte

```
pip install janome
python -m surge_adapter.trim_vocabulary Qwen3.5-2B-IQ4_XS.gguf small.gguf --english 4000 --japanese
llama-server -m small.gguf -c 2048 -np 1 --jinja --cache-ram 0 --ctx-checkpoints 2 --no-repack -b 128 -ub 128
```

The first command takes tokens out of a GGUF file: other languages, Chinese words that are
not Japanese (`--japanese`, looked up in the janome dictionary) and all but the most common
English. The remaining weights are unchanged. 25,989 of the 248,320 tokens of Qwen3.5-2B stay and
the file shrinks from 1,173 to 790 MB. A word whose token is gone is still read and written,
in smaller pieces. Of 938 prompts, records and questions, 16 are split
differently, all because of "CSV".
Without `--english` and `--japanese` more is kept: about 56,000 tokens, 61 MiB more in use.

Where the memory goes, server and Python together (Linux):

| | First version | Now |
| --- | --- | --- |
| Weights in use, server program | about 821 | 773 |
| Cache, checkpoints, work space | 142 | 128 |
| Python with SURGE Core | 55 | 34 |
| **Total** | **1,018 MiB** | **936 MiB** |

One decimal gigabyte is 954 MiB. Of the 55 MiB of Python, 20 were the benchmark's own notes.

## Results

### Smaller, with the same answers

Qwen3.5-2B IQ4_XS, 84 synthetic questions per set, without idle time, GitHub runners, 4 threads, no GPU:

| Right answers | First version | Now |
| --- | --- | --- |
| `dev2` (tuning) | 81 | 81 |
| `test2` (tuning) | 79 | 82 |
| `test3` | 78 | 75 |
| **Total of 252** | **238** | **238** |
| Peak memory, server + Python | 996 to 1,018 MiB | **936 MiB** |

The kind of processor alone changes a few answers, and the two columns ran on different ones. The first half of
`test3` with both vocabularies on one machine: 40 before and 39 now, on each of two kinds (EPYC 9V45
and 9V74). The second half had 38 before (9V45) and 36 now (7763) and was not compared on one machine.

On a Windows runner, 12 of 12 with and without idle time, server at most 892 MiB and Python 31 MiB.
A question that arrives during a thought takes over within 0.01 s on both systems.

### Before and after the change to the loop

Measured once with the first version, before the questions had been used for anything: `test3`, 84 questions,
about 400 records each half. "Before" is the loop this started from (99a42b9) on the same trimmed model.

| Qwen3.5-2B, trimmed | Right before | Right now | Wrong answers | Peak memory, server + Python |
| --- | --- | --- | --- | --- |
| IQ4_XS | 69 | **78** | 12 → 5 | 963 + 55 = **1,018 MiB** |
| Q4_K_M | 68 | **80** | 10 → 3 | 1,064 + 44 = 1,108 MiB |

The rest were answered "not in the records". Most of the gain is in questions that go
through somebody unnamed (IQ4_XS 6 → 8 of 12, Q4_K_M 3 → 9) and in looking up a
company (8 → 12 and 7 → 12).

The same questions one after another with 90 seconds of idle time after each, IQ4_XS:

| | Without idle time | With idle time |
| --- | --- | --- |
| Right | 78 | 77 |
| Median time to answer | 11.7 s and 13.7 s | 3.9 s and 4.1 s |
| Prepared when asked | 0 | 48 (47 right) |

(One figure per half, because the halves ran on different machines.) Of the 48,
28 were worded exactly as expected and took no model call. The other 20 took about 4 seconds to
recognize. People repeat their wording less than these questions do, so expect
fewer of the former.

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
- **Weights in four bits.** Storing the token rows that way saved about 45 MiB, and answers to
  counting questions fell from 23 to 9 of 24.
- **The cache in 8 bits** (`-ctk q8_0 -ctv q8_0`) saves only 9 MiB. It is off, because the total fits without it.
- **Dropping more tokens.** An earlier `--japanese` also dropped words such as 万円 and 一般. On the same
  kind of processor the first half of `test3` fell to 36 of 42. With them back it is 39.
- **Dropping tokens such as `{"`.** The model then lays out its JSON replies differently and answers worse.
  They are always kept.
- **Fewer checkpoints** in llama-server save about 38 MiB and take about 2.5 times as long.

## Limits

- All records and questions are synthetic, and written by the same author as the loop.
- Idle time makes answers quicker, not better. What improves them is the second look.
- Interests carry over only between subjects written in 「」 or people with さん, 様 or 氏,
  and only for questions about one of them.
- Thoughts and their steps are kept in the journal, which grows with them. Nothing is removed yet.
- Windows is measured on a GitHub runner. Not measured on a laptop: speed, battery, heat.

## Measuring it

`tools/benchmark_resident_mind.py model.gguf out.json --split dev2 --idle 90` asks
the same questions with and without idle time in between and samples memory.
`tools/measure_server_memory.py` compares server settings. `dev2` and `test2` were used
for tuning. `test3` (`tools/resident_corpus.py`) was run once after the last
change to the loop. Since then it has been used to compare memory settings, so it is no longer unseen.
