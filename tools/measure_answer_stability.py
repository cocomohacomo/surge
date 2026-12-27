#!/usr/bin/env python3
"""Ask the same questions in two orders and count the answers that change.

llama-server reuses the start of the previous prompt, so the question asked
before can shift a small model's close decisions. Also tries asking once more
when an answer is thrown away because its numbers are not in the note.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

import surge_adapter.long_term_memory as memory  # noqa: E402
from evaluate_memory_answers import CHAT, EMBEDDING, load, outcome, server  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402

RETRY = ("「{answer}」は、メモ{note}に書かれていません。メモに書かれている言葉だけで答え直してください。"
         "聞かれていることがメモに書かれていなければ、note を 0 にしてください。")
# The case found on a real PC, asked after the packaged app's warm-up.
MARKED = ("営業の定例は前は何曜日だった?", [
    "営業部の定例会議は毎週火曜日の10時から第2会議室で行う。（注: 「毎週火曜日」は古い情報。2026-05-10に「毎週水曜日」へ変わった）",
    "青葉商事への見積書は佐藤さんが担当している。",
    "営業部の定例会議は毎週水曜日の10時からに変わった。（注: 「毎週水曜日」の前は「毎週火曜日」（2026-04-01））"])


def ask(question, notes, url):
    """Return (reply, reply after one more try or None)."""
    calls = []
    original = memory._call

    def record(target, body=None, **options):
        reply = original(target, body, **options)
        calls.append((body, reply["choices"][0]["message"]["content"]))
        return reply
    memory._call = record
    try:
        reply = memory.answer(question, notes, url)
        body, content = calls[-1]
        value = json.loads(content)
        if reply["found"] or not value["note"] or not value["answer"].strip():
            return reply, None
        body = {**body, "messages": body["messages"] + [
            {"role": "assistant", "content": content}, {"role": "user", "content": RETRY.format(**value)}]}
        again = json.loads(original(url + "/v1/chat/completions", body)["choices"][0]["message"]["content"])
    finally:
        memory._call = original
    text = again["answer"].strip()
    ordered = sorted(notes, key=lambda note: note["date"])
    found = bool(again["note"] and text) and memory._numbers_are_in(text, ordered[again["note"] - 1]["text"])
    return reply, {"found": found, "answer": text if found else "", "rejected": value["answer"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--model", choices=CHAT, default="qwen3.5-2b")
    args = parser.parse_args()
    notes, cases = load()
    with tempfile.TemporaryDirectory() as folder, \
            server(*EMBEDDING, 8081, "--embeddings", "--pooling", "mean", "-c", "2048", "-ub", "2048",
                   "-b", "2048") as (url, _, _):
        index = memory.EmbeddingIndex(memory.ServerEmbedder(url))
        with SemanticCoreBridge(Path(folder) / "memory.journal") as core:
            store = memory.LongTermMemory(core, index)
            store.add_records([{"date": f"2026-{1 + n % 11:02d}-{1 + n * 7 % 28:02d}", "text": text}
                               for n, text in enumerate(notes.values())])
            found = {case["id"]: store.search(case["question"]) for case in cases}
        index.close()
    report, answers = {"model": args.model}, {}
    for name, extra in (("no_repack", ["--no-repack"]), ("repack", [])):
        with server(*CHAT[args.model], 8080, "--jinja", "-c", "4096", "--cache-ram", "0",
                    "--ctx-checkpoints", "2", *extra) as (url, _, _):
            for order, asked in (("forward", cases), ("reverse", cases[::-1])):
                first, second, seconds, retried = Counter(), Counter(), [], []
                for case in asked:
                    started = time.perf_counter()
                    reply, again = ask(case["question"], found[case["id"]], url)
                    seconds.append(time.perf_counter() - started)
                    result = outcome(case, reply)
                    after = result if again is None else outcome(case, again)
                    first[result] += 1
                    second[after] += 1
                    answers[name, order, case["id"]] = (result, reply["answer"])
                    if again is not None:
                        retried.append([case["id"], again["rejected"], result, again["answer"], after])
                report[f"{name} {order}"] = {"outcomes": dict(first), "with_retry": dict(second),
                                             "median_seconds": round(median(seconds), 2), "retried": retried}
            marked = [{"date": f"2026-04-0{n}", "text": text} for n, text in enumerate(MARKED[1], 1)]
            report[f"{name} marked"] = [ask(MARKED[0], marked, url) for _ in range(2)]
    pairs = {"order, no_repack": (("no_repack", "forward"), ("no_repack", "reverse")),
             "order, repack": (("repack", "forward"), ("repack", "reverse")),
             "repack, forward": (("no_repack", "forward"), ("repack", "forward"))}
    report["changed"] = {}
    for label, (one, two) in pairs.items():
        both = [(answers[(*one, c["id"])], answers[(*two, c["id"])]) for c in cases]
        report["changed"][label] = {"outcome": sum(a[0] != b[0] for a, b in both),
                                    "text": sum(a[1] != b[1] for a, b in both), "cases": len(both)}
    text = json.dumps(report, ensure_ascii=False, indent=1)
    Path(args.output).write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
