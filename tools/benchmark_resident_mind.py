#!/usr/bin/env python3
"""Does thinking between questions help? The same questions, with and without idle time.

Records and questions come from tools/thought_loop_corpus.py. In one round the
questions are asked one after another in random order, with idle time after each
that the resident mind spends on the questions it expects. In the other the
plain loop gets the same questions and no idle time. Then the whole resident mind
is run, and questions are put to it while it is thinking.
"""
from __future__ import annotations

import argparse
import json
import os
import random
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

import resident_corpus  # noqa: E402,F401  (adds test3)
from benchmark_thought_loop import correct  # noqa: E402
from measure_server_memory import PORT, SETTINGS, resident_mib  # noqa: E402
from surge_adapter.prepared_thoughts import PreparedLoop  # noqa: E402
from surge_adapter.resident_mind import FOCUS_RECORDS, InterruptibleChatModel, ResidentMind  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import ThoughtLoop  # noqa: E402
from surge_adapter.thought_memory import ThoughtMemory  # noqa: E402
from thought_loop_corpus import build  # noqa: E402


SWITCHES = 10


def answer(loop, case):
    first, started = len(loop.model.calls), time.perf_counter()
    try:
        reply = loop.run(case["question"])
    except ValueError as exc:
        reply = {"found": None, "answer": "", "reused": False, "error": str(exc)}
    return {"id": case["id"], "kind": case["kind"], "question": case["question"], "accept": case["accept"],
            "answer": reply["answer"], "correct": correct(case, reply), "prepared": reply["reused"],
            "seconds": round(time.perf_counter() - started, 2), "calls": len(loop.model.calls) - first,
            "replies": [c["reply"] for c in loop.model.calls[first:]]}


def answer_all(loop, cases):
    return [answer(loop, case) for case in cases]


def with_idle_time(loop, cases, idle):
    """Returns the rows and the seconds spent thinking."""
    rows, thinking = [], 0.0
    for case in cases:
        rows.append(answer(loop, case))
        loop.focus = loop.memory.search(case["question"])[:FOCUS_RECORDS]
        started = time.perf_counter()
        while time.perf_counter() - started < idle and (thought := loop.next_thought()) is not None:
            loop.think(thought)
        thinking += time.perf_counter() - started
    return rows, round(thinking)


def switching(split, seed):
    """Put questions to a mind that is busy thinking: seconds until it turns to each, and until the answer."""
    records, cases = build(split, seed)
    random.Random(seed).shuffle(cases)
    model = InterruptibleChatModel(f"http://127.0.0.1:{PORT}")
    turned, answered = [], []
    with tempfile.TemporaryDirectory() as folder, ResidentMind(
            Path(folder) / "memory.sgj", model, may_think=lambda: True) as mind:
        mind.remember(records).result()
        for number, case in enumerate(cases[:SWITCHES]):
            deadline = time.perf_counter() + 30
            while number and mind.state not in ("thinking", "resting") and time.perf_counter() < deadline:
                time.sleep(0.01)
            time.sleep(0.5 + 0.37 * number)  # at a different point of a call each time
            thinking, started = mind.state == "thinking", time.perf_counter()
            reply = mind.ask(case["question"])
            while mind.state != "answering" and not reply.done():
                time.sleep(0.0005)
            if thinking:
                turned.append(round(time.perf_counter() - started, 3))
            reply.result()
            answered.append(round(time.perf_counter() - started, 1))
    return {"turned_seconds": turned, "answered_seconds": answered}


def report(name, rows):
    kinds = {k: sum(r["correct"] for r in rows if r["kind"] == k) for k in dict.fromkeys(r["kind"] for r in rows)}
    prepared = [r for r in rows if r["prepared"]]
    print(name, f"{sum(r['correct'] for r in rows)}/{len(rows)}", kinds, "median s", median(r["seconds"] for r in rows),
          "calls", round(sum(r["calls"] for r in rows) / len(rows), 1), "prepared", len(prepared), "of which correct",
          sum(r["correct"] for r in prepared), "median s", median([r["seconds"] for r in prepared] or [0]), flush=True)


def run(model_path, setting, split, seeds, idle, output, questions=None):
    server = subprocess.Popen(
        [os.environ.get("LLAMA_SERVER", "llama-server"), "-m", model_path, "--host", "127.0.0.1", "--port", str(PORT),
         "-np", "1", "--threads", os.environ.get("SURGE_MODEL_THREADS", "4"), "--jinja", *SETTINGS[setting]],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    result = {"setting": setting, "split": split, "seeds": seeds, "idle": idle, "idle_rows": [], "plain_rows": []}
    try:
        for _ in range(300):
            if server.poll() is not None:
                raise RuntimeError(f"llama-server exited with {server.returncode}")
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        model = InterruptibleChatModel(f"http://127.0.0.1:{PORT}")
        peak, both, mind, done = {"total": 0}, {"total": 0}, None, threading.Event()

        def watch():
            nonlocal peak, both
            while not done.wait(0.05):
                now = resident_mib(server.pid)
                peak = max(peak, now, key=lambda m: m["total"])
                if mind is not None and mind.poll() is None:
                    try:
                        own = resident_mib(mind.pid)
                    except (OSError, KeyError):  # just ended
                        continue
                    both = max(both, {"total": now["total"] + own["total"], "server": now, "mind": own},
                               key=lambda m: m["total"])
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        for seed in seeds:
            records, cases = build(split, seed)
            random.Random(seed).shuffle(cases)
            cases = cases[:questions]
            for name in ("idle_rows", "plain_rows"):
                if name == "idle_rows" and not idle:
                    continue
                with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "memory.sgj") as core:
                    memory = ThoughtMemory(core)
                    memory.add_records(records)
                    if name == "idle_rows":
                        rows, thinking = with_idle_time(PreparedLoop(model, memory), cases, idle)
                        print("seed", seed, "thinking s", thinking)
                    else:
                        rows = answer_all(ThoughtLoop(model, memory), cases)
                for row in rows:  # the log outlives the artifact
                    print(name, json.dumps(row, ensure_ascii=False))
                result[name] += rows
                report(name, result[name])
                model.calls.clear()
        # in a process of its own, so that what this tool keeps for the report is not counted
        mind = subprocess.Popen([sys.executable, __file__, "--switching", split, str(seeds[0])], stdout=subprocess.PIPE)
        result["switching"] = json.loads(mind.communicate()[0])
        done.set()
        watcher.join()
        result["server_peak_mib"], result["together_peak_mib"] = peak, both
        for key in ("switching", "server_peak_mib", "together_peak_mib"):
            print(key, json.dumps(result[key]), flush=True)
    finally:
        server.terminate()
        server.wait(timeout=60)
    Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main():
    if sys.argv[1:2] == ["--switching"]:
        print(json.dumps(switching(sys.argv[2], int(sys.argv[3]))))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="GGUF file")
    parser.add_argument("output")
    parser.add_argument("--setting", choices=SETTINGS, default="under_1gb")
    parser.add_argument("--split", choices=("dev", "test", "dev2", "test2", "test3"), default="dev2")
    parser.add_argument("--seeds", type=int, nargs="+", default=[0])
    parser.add_argument("--questions", type=int, help="ask only the first so many of each seed")
    parser.add_argument("--idle", type=float, default=120, help="idle seconds after each question; 0 skips that round")
    args = parser.parse_args()
    run(args.model, args.setting, args.split, args.seeds, args.idle, args.output, args.questions)


if __name__ == "__main__":
    main()
