# Thought loop 99a42b9, CPU only

Speed check without a GPU. `--split dev --seeds 0` (42 questions), methods loop_surge and
search, one run per set. dev was used during development, so the correct counts here are
not a measure of accuracy; use the test2 result in `../thought-loop-v2-99a42b9`.

llama.cpp b13723 CPU build, 4 threads, i7-7700 (4 cores), 30 GB RAM, Ubuntu 26.04.
This is a desktop, not the target laptop (i5-10310, 8 GB), and not Windows.

| model | method | correct | median s | 90th percentile s | max s | server peak MiB | errors |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Qwen3.5-2B | loop_surge | 41/42 | 31.1 | 43.3 | 56.0 | 1491 | 0 |
| Qwen3.5-2B | search | 18/42 | 32.8 | 34.9 | 45.7 | 1532 | 1 |
| Qwen3.5-4B | loop_surge | 40/42 | 78.7 | 105.5 | 136.3 | 3076 | 0 |
| Qwen3.5-4B | search | 25/42 | 84.3 | 89.8 | 102.4 | 3081 | 0 |

The two-step questions (hop) are the slowest in the loop: median 46.7 s with 2B and
121.2 s with 4B.
