#!/usr/bin/env python3
"""Does thinking ahead help? Same questions, same model, with and without idle time first.

Records and questions come from tools/thought_loop_corpus.py. The model first
gets idle time over the records, then every question is asked twice: once by a
loop that has the prepared thoughts and once by one that has not. Also measures
how long a question waits for the idle thought it breaks off.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from benchmark_thought_loop import correct  # noqa: E402
from measure_server_memory import PORT, SETTINGS, resident_mib  # noqa: E402
from surge_adapter.prepared_thoughts import NOTE_DOWN, PreparedLoop  # noqa: E402
from surge_adapter.resident_mind import Interrupted, InterruptibleChatModel  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import ThoughtLoop  # noqa: E402
from surge_adapter.thought_memory import ThoughtMemory  # noqa: E402
from thought_loop_corpus import build  # noqa: E402


def answer_all(loop, cases):
    rows = []
    for case in cases:
        first, started = len(loop.model.calls), time.perf_counter()
        try:
            reply = loop.run(case["question"])
        except ValueError as exc:
            reply = {"found": None, "answer": "", "error": str(exc)}
        rows.append({"id": case["id"], "kind": case["kind"], "question": case["question"], "accept": case["accept"],
                     "answer": reply["answer"], "correct": correct(case, reply),
                     "seconds": round(time.perf_counter() - started, 2), "calls": len(loop.model.calls) - first,
                     "replies": [c["reply"] for c in loop.model.calls[first:]]})
    return rows


def break_off(model, records):
    """Seconds until an interrupted idle call returns, and until the next reply starts from a free server."""
    waits = []
    for record in records:
        timer = threading.Timer(0.5, model.interrupt)
        model.begin_idle()
        started = time.perf_counter()
        timer.start()
        try:
            model.complete(NOTE_DOWN, "メモ: " + record["text"] * 6)
        except Interrupted:
            stopped = time.perf_counter()
            model.end_idle()
            urllib.request.urlopen(f"{model.base_url}/slots", timeout=60).read()  # answered between batches
            waits.append(round(max(0.0, stopped - started - 0.5) + time.perf_counter() - stopped, 2))
        finally:
            timer.cancel()
            model.end_idle()
    return waits


def run(model_path, setting, split, seeds, budget, output):
    server = subprocess.Popen(
        [os.environ.get("LLAMA_SERVER", "llama-server"), "-m", model_path, "--host", "127.0.0.1", "--port", str(PORT),
         "-np", "1", "--threads", os.environ.get("SURGE_MODEL_THREADS", "4"), "--jinja", *SETTINGS[setting]],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    result = {"setting": setting, "split": split, "seeds": seeds, "thinking": [], "prepared": [], "unprepared": []}
    try:
        for _ in range(300):
            if server.poll() is not None:
                raise RuntimeError(f"llama-server exited with {server.returncode}")
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        model, peak = InterruptibleChatModel(f"http://127.0.0.1:{PORT}"), {"total": 0}
        for seed in seeds:
            records, cases = build(split, seed)
            with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "memory.sgj") as core:
                memory = ThoughtMemory(core)
                memory.add_records(records)
                loop, started, thoughts, first = PreparedLoop(model, memory), time.perf_counter(), 0, len(model.calls)
                while time.perf_counter() - started < budget and (thought := loop.next_thought()) is not None:
                    loop.think(thought)
                    thoughts += 1
                    peak = max(peak, resident_mib(server.pid), key=lambda m: m["total"])
                    if thoughts % 50 == 0:
                        print(seed, thoughts, round(time.perf_counter() - started), thought, flush=True)
                result["thinking"].append({
                    "seed": seed, "records": len(records), "thoughts": thoughts, "calls": len(model.calls) - first,
                    "seconds": round(time.perf_counter() - started), "finished": loop.next_thought() is None,
                    "facts": {memory.records[k]["text"]: v for k, v in loop.facts.items() if v},
                    "process_mib": resident_mib(os.getpid())["total"]})
                result["prepared"] += answer_all(loop, cases)
            with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "memory.sgj") as core:
                memory = ThoughtMemory(core)
                memory.add_records(records)
                result["unprepared"] += answer_all(ThoughtLoop(model, memory), cases)
            peak = max(peak, resident_mib(server.pid), key=lambda m: m["total"])
        result["server_peak_mib"] = peak
        result["break_off_seconds"] = break_off(model, records[:10])
    finally:
        server.terminate()
        server.wait(timeout=60)
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for arm in ("prepared", "unprepared"):
        rows = result[arm]
        kinds = {k: sum(r["correct"] for r in rows if r["kind"] == k) for k in dict.fromkeys(r["kind"] for r in rows)}
        for row in rows:  # the log is the only copy that outlives the artifact
            print(arm, json.dumps(row, ensure_ascii=False))
        print(arm, f"{sum(r['correct'] for r in rows)}/{len(rows)}", kinds, "median s",
              median(r["seconds"] for r in rows), "mean calls", round(sum(r["calls"] for r in rows) / len(rows), 1))
    print({k: v for k, v in result.items() if k in ("server_peak_mib", "break_off_seconds")},
          [{k: v for k, v in t.items() if k != "facts"} for t in result["thinking"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="GGUF file")
    parser.add_argument("output")
    parser.add_argument("--setting", choices=SETTINGS, default="small_batch")
    parser.add_argument("--split", choices=("dev", "test", "dev2", "test2"), default="dev2")
    parser.add_argument("--seeds", type=int, nargs="+", default=[0])
    parser.add_argument("--budget", type=float, default=7200, help="idle seconds per seed")
    args = parser.parse_args()
    run(args.model, args.setting, args.split, args.seeds, args.budget, args.output)


if __name__ == "__main__":
    main()
