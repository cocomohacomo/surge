"""MODEL SPLIT SEED: the thought loop on the tuning questions, with what it did on wrong answers."""
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from statistics import median
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [os.environ.get("ADAPTER", str(ROOT)), str(ROOT / "tools")]  # ADAPTER: another checkout to measure
from surge_adapter.semantic_core_bridge import SemanticCoreBridge
from surge_adapter.thought_loop import LocalChatModel, ThoughtLoop
from surge_adapter.thought_memory import ThoughtMemory
import resident_corpus  # noqa: F401
from benchmark_thought_loop import correct
from thought_loop_corpus import build

PORT = 8098
SMALL = "-c 2048 --cache-ram 0 --ctx-checkpoints 2 --no-repack -b 128 -ub 128".split()


def answer(loop, case):
    first, started = len(loop.model.calls), time.perf_counter()
    try:
        reply = loop.run(case["question"])
    except ValueError as exc:
        reply = {"found": None, "answer": f"error {exc}"}
    return {**case, "answer": reply["answer"], "correct": correct(case, reply), "calls": len(loop.model.calls) - first,
            "seconds": round(time.perf_counter() - started, 2), "replies": [c["reply"] for c in loop.model.calls[first:]]}


path, split, seed = sys.argv[1:]
server = subprocess.Popen([os.environ["LLAMA_SERVER"], "-m", path, "--host", "127.0.0.1", "--port", str(PORT), "-np", "1",
                           "--threads", "4", "--jinja", *SMALL], stdout=-3, stderr=-3)
while True:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).read()
        break
    except OSError:
        time.sleep(1)
model = LocalChatModel(f"http://127.0.0.1:{PORT}")
records, cases = build(split, int(seed))
with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "m.sgj") as core:
    memory = ThoughtMemory(core)
    memory.add_records(records)
    loop = ThoughtLoop(model, memory)
    rows = [answer(loop, case) for case in cases]
    for row in rows:
        if row["correct"]:
            continue
        run = memory.run_id(row["question"])
        print("BAD", row["kind"], row["question"], row["accept"], "->", row["answer"], "|", row["replies"][0])
        for s in memory.steps(run):
            print("   ", s["pick"], s["ask"], "=>", [f"{f['value']} <{memory.records[f['record']]['text'][:60]}>" for f in memory.findings(s["id"])])
        print("    ", [r for r in row["replies"] if "words" in r])
kinds = {k: sum(r["correct"] for r in rows if r["kind"] == k) for k in dict.fromkeys(r["kind"] for r in rows)}
print("SUM", split, seed, sum(r["correct"] for r in rows), len(rows), kinds, "median s", median(r["seconds"] for r in rows),
      "calls", round(sum(r["calls"] for r in rows) / len(rows), 1))
server.terminate()
