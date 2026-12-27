# Thought loop, first version (a4d2946)

One production run of `tools/benchmark_thought_loop.py` with `--split test --seeds 1 2`
(84 questions), six methods and three models, no conditions changed after seeing results.
`summary.json` is the output of `summarize`; `dev-2b.json` is the check made before the run
(`--split dev --seeds 0`).

- llama.cpp b13723 Vulkan build, GTX 1060 6 GB, i7-7700, 30 GB RAM, Ubuntu 26.04.
- Times are GPU times and do not describe a CPU-only computer.
- `full` reuses the prompt already read, so its median leaves out the first long read.
