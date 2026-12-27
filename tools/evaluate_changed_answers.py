#!/usr/bin/env python3
"""Does marking changes and conflicts help a local LLM answer? Needs llama-server.

The same model answers the same questions from the same search results, with
and without the marks. "told" adds the warnings that the program itself prints
about conflicts; "warned" counts questions that got one, right or wrong. An answer is right when it holds the
wanted value; "without_old_value" leaves out those that also repeat the old one,
such as "changed from A to B". Notes and questions are synthetic.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from compare_memory_projectors import mcnemar_p  # noqa: E402
from evaluate_memory_answers import CHAT, is_correct, load as load_questions, server  # noqa: E402
from evaluate_memory_changes import detect, load  # noqa: E402
from surge_adapter.long_term_memory import LongTermMemory, answer  # noqa: E402
from surge_adapter.memory_changes import read_facts  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402


def questions():
    """Yield (kind, question, wanted values, unwanted values, case)."""
    for case in load():
        if case["expected"] == "none" or case["split"] == "dev":
            continue
        subject = re.split("は|を", case["old"]["text"])[0]
        old, new = ([f.value for f in read_facts("record/x", case[n]["date"], case[n]["text"])] for n in ("old", "new"))
        now = f"{subject}は今どうなっていますか？"
        if case["expected"] == "update":
            stale = [v for v in old[:1] if v not in case["current"] and case["current"] not in v]
            yield "current", now, [case["current"]], stale, case
            if stale:
                yield "before", f"{subject}は、変更される前はどうなっていましたか？", stale, [], case
        elif detect(case)[0] == "conflict":
            yield "conflict", now, [old[-1], new[-1]], [], case


def plain(text):
    return re.sub(r"[\s,]", "", unicodedata.normalize("NFKC", text))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--model", choices=CHAT, default="qwen3.5-2b")
    args = parser.parse_args()
    asked = list(questions())
    texts, others = load_questions()
    others = [case for case in others if case["split"] == "dev"]
    rows, hits = [], defaultdict(list)
    with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "m.journal") as core, \
            server(*CHAT[args.model], 8080, "--jinja", "-c", "4096", "--cache-ram", "0",
                   "--ctx-checkpoints", "2") as (url, _, revision):
        memory = LongTermMemory(core)
        memory.add_records([case[n] for *_, case in asked for n in ("old", "new")]
                           + [{"date": "2026-01-01", "text": text} for text in texts.values()])
        disputed = {frozenset((c.old.text, c.new.text)) for c in memory.changes.open_conflicts()}
        warned, alone = Counter(), Counter()
        for kind, question, wanted, unwanted, case in asked:
            pair = frozenset((case["old"]["text"], case["new"]["text"]))
            if kind == "conflict" and pair not in disputed:
                continue  # a later note in the pool settles it
            found = memory.search(question)
            for arm, notes in (("search", found), ("marked", memory.with_changes(found, question))):
                reply = answer(question, notes, url)
                text = plain(reply["answer"])
                good = all(plain(v) in text for v in wanted)
                alone[kind, arm] += good and not any(plain(v) in text for v in unwanted)
                hits[kind, arm].append(good)
                rows.append({"id": case["id"], "kind": kind, "arm": arm, "correct": good, "question": question,
                             "wanted": wanted, "answer": reply["answer"], "notes": [n["text"] for n in notes]})
            warnings = memory.disputes(notes, reply["answer"])
            warned[kind] += bool(warnings)
            hits[kind, "told"].append(good or kind == "conflict" and any(
                frozenset((c.old.text, c.new.text)) == pair for c in warnings))
        # Questions about other notes in the same memory: marks must not lead the model astray.
        for case in others:
            found = memory.search(case["question"])
            for arm, notes in (("search", found), ("marked", memory.with_changes(found, case["question"]))):
                reply = answer(case["question"], notes, url)
                hits["other", arm].append(is_correct(case, reply))
                rows.append({"id": case["id"], "kind": "other", "arm": arm, "correct": hits["other", arm][-1],
                             "question": case["question"], "wanted": case["accept"], "answer": reply["answer"],
                             "notes": [n["text"] for n in notes]})
            hits["other", "told"].append(hits["other", "marked"][-1])
            warned["other"] += bool(memory.disputes(notes, reply["answer"]))
    kinds = dict.fromkeys(kind for kind, _ in hits)
    report = {"model": args.model, "revision": revision, "scores": {
        kind: {arm: f"{sum(hits[kind, arm])}/{len(hits[kind, arm])}" for arm in ("search", "marked", "told")}
        | {"without_old_value": {arm: alone[kind, arm] for arm in ("search", "marked")}, "warned": warned[kind], "p": mcnemar_p(hits[kind, "search"], hits[kind, "marked"])} for kind in kinds}}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    for row in rows:
        if not row["correct"]:
            print("WRONG", json.dumps(row, ensure_ascii=False))
    Path(args.output).write_text(json.dumps({**report, "rows": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
