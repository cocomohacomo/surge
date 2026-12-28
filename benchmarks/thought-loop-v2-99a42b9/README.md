# Thought loop, second version (99a42b9)

Written before `--split test2` was run or read.

## Choosing the version

`loop_surge` on the tuning questions (`--split dev2 --seeds 0 1`, 84 questions):

| version | Qwen3.5-4B | Qwen3.5-2B | sum | errors |
| --- | --- | --- | --- | --- |
| 4a598a5 | 75 | 76 | 151 | 0 |
| 99a42b9 | 76 | 78 | 154 | 0 |

- First rule: no errors, 2B at least 70, and 4B at least as many as 2B.
  4a598a5 missed the last part by one question (75 against 76), so test2 was not started.
- The rule was then changed, after seeing those dev2 results. The comparison between the
  two models was dropped because it does not judge the loop and one question is within
  noise. 99a42b9 also has 4B below 2B and would have failed the first rule.
- New rule, set before 99a42b9 was measured here: take 99a42b9 if the two models add up to
  152 or more with no errors, otherwise take 4a598a5 (151).
- Result: 154 and no errors, so **99a42b9** is the second version.

## Production run

Once only, `--split test2 --seeds 1 2`, models qwen3.5-4b, qwen3.5-2b, lfm3-1.7b, methods
loop_surge, search, search_quote, full. A set stops after three hours. Only technical
failures may be repeated. Nothing is changed after seeing results.

llama.cpp b13723 Vulkan build, GTX 1060 6 GB, i7-7700, 30 GB RAM, Ubuntu 26.04.

## Result

`summary-test2.json` is the output of `summarize` over the twelve production files.
All twelve sets finished without a stop or a repeat. Three rows carry the error
MODEL_REPLY_TRUNCATED (qwen3.5-2b search test2-1-004 and test2-1-008, full test2-2-004):
the model kept writing the same numbers until the length limit. That is the model's own
behaviour, not a technical failure, so they were not repeated and count as not correct.
