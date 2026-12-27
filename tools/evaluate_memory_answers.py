#!/usr/bin/env python3
"""Measure note retrieval and grounded answers over synthetic Japanese notes.

Needs llama-server and downloads the models. Labels are not independently
adjudicated, so this shows how methods compare here, not real-world accuracy.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
from collections import Counter
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from compare_memory_projectors import peak_rss_mib as linux_peak_rss_mib, wilson  # noqa: E402
from surge_adapter.long_term_memory import (  # noqa: E402
    BigramIndex, EmbeddingIndex, LocalServerError, LongTermMemory, ServerEmbedder, answer)
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/semantic"
THREADS = os.environ.get("SURGE_MODEL_THREADS", "4")
# Failures seen in real use: question, notes in ranked order, accepted answers.
REPORTED = [("経費の申請はいつまでに出せばいい？", ["経費精算の締め日は毎月25日。"], ["25日"]),
            ("経費の申請はいつまでに出せばいい？", ["経費精算の締め日は毎月25日。", "領収書は電子データで提出する。",
                                         "経費精算の承認者が課長に変わった。"], ["25日"])]
EMBEDDING = ("keisuke-miyako/ruri-v3-30m-gguf-q8_0", None)
CHAT = {"qwen3.5-4b": ("unsloth/Qwen3.5-4B-GGUF", "Qwen3.5-4B-Q4_K_M.gguf"),
        "gemma-4-e2b": ("unsloth/gemma-4-E2B-it-GGUF", "gemma-4-E2B-it-Q4_K_M.gguf"),
        "qwen3.5-2b": ("unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf"),
        "lfm3-1.7b": ("LiquidAI/LFM3-1.7B-GGUF", "LFM3-1.7B-Q4_K_M.gguf")}


def load():
    """Return ({note id: text}, questions)."""
    questions = json.loads((FIXTURES / "memory_questions_ja_v0.1.json").read_text(encoding="utf-8"))
    corpus = json.loads((FIXTURES / questions["notes_from"]).read_text(encoding="utf-8"))
    notes = {f"{c['id']}:{n}": text for c in corpus["clusters"] for n, text in enumerate(c["members"], 1)}
    notes.update((case["id"], case["information"]) for case in corpus["cases"])
    notes.update(questions["extra_notes"])
    return notes, questions["cases"]


def is_correct(case, reply):
    if case["kind"] == "none":
        return not reply["found"]
    text = "".join(unicodedata.normalize("NFKC", reply["answer"]).split()).replace(",", "")
    return reply["found"] and any(unicodedata.normalize("NFKC", a) in text for a in case["accept"])


@contextmanager
def server(repo, filename, port, *options):
    from huggingface_hub import HfApi, hf_hub_download
    info = HfApi().model_info(repo)
    if filename is None:
        filename, = [f.rfilename for f in info.siblings if f.rfilename.endswith(".gguf")]
    process = subprocess.Popen([
        os.environ.get("LLAMA_SERVER", "llama-server"), "-m", hf_hub_download(repo, filename, revision=info.sha),
        "--host", "127.0.0.1", "--port", str(port), "-np", "1", "--threads", THREADS, *options,
        *os.environ.get("SURGE_LLAMA_OPTIONS", "").split()])
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(180):
            if process.poll() is not None:
                raise RuntimeError(f"llama-server exited with {process.returncode}")
            try:
                urllib.request.urlopen(base + "/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("llama-server did not become ready")
        yield base, process.pid, info.sha
    finally:
        process.terminate()
        process.wait(timeout=30)


def outcome(case, reply):
    """A confident wrong answer is worse than saying nothing was found."""
    if is_correct(case, reply):
        return "correct"
    if reply["answer"].startswith("ERROR"):
        return "error"
    return "wrong_answer" if reply["found"] else "missed"


def peak_rss_mib(pid):
    return linux_peak_rss_mib(pid) if Path("/proc").is_dir() else None


def share(hits):
    return {"correct": sum(hits), "cases": len(hits), "ci95": wilson(sum(hits), len(hits))}


def by_kind(cases, hits):
    kinds = {}
    for case, hit in zip(cases, hits):
        kinds.setdefault(case["kind"], []).append(hit)
    return {kind: f"{sum(h)}/{len(h)}" for kind, h in kinds.items()}


def run(output, model, splits):
    notes, cases = load()
    cases = [c for c in cases if c["split"] in splits]
    ids = {text: key for key, text in notes.items()}
    assert len(ids) == len(notes)
    report = {"notes": len(notes), "model": model, "retrieval": {}, "answers": {}, "rows": []}
    with tempfile.TemporaryDirectory() as folder, \
            server(*EMBEDDING, 8081, "--embeddings", "--pooling", "mean", "-c", "2048", "-ub", "2048",
                   "-b", "2048") as (embed_url, embed_pid, revision):
        store = Path(folder) / "memory.journal"
        with SemanticCoreBridge(store) as core:
            LongTermMemory(core).add_records([  # spread over the year, unrelated to the order of the notes
                {"date": (date(2026, 1, 1) + timedelta(days=n * 37 % 331)).isoformat(), "text": text}
                for n, text in enumerate(notes.values())])
        for name, index in (("bigram", BigramIndex()), ("embedding", EmbeddingIndex(ServerEmbedder(embed_url)))):
            with SemanticCoreBridge(store) as core:  # reopened, as after a restart
                memory = LongTermMemory(core, index)
                memory.search("準備")
                seconds, found = [], {}
                for case in cases:
                    started = time.perf_counter()
                    found[case["id"]] = memory.search(case["question"])
                    seconds.append(time.perf_counter() - started)
            index.close()
            tops = {c["id"]: [ids[n["text"]] for n in found[c["id"]]] for c in cases}
            report["retrieval"][name] = {"median_seconds": round(median(seconds), 4)}
            for split in splits:
                placed = [c for c in cases if c["notes"] and c["split"] == split]
                first = [bool(set(tops[c["id"]][:1]) & set(c["notes"])) for c in placed]
                third = [bool(set(tops[c["id"]]) & set(c["notes"])) for c in placed]
                report["retrieval"][name][split] = {
                    "top1": share(first), "top3": share(third), "top3_by_kind": by_kind(placed, third)}
        report["embedding_model"] = {"repo": EMBEDDING[0], "revision": revision, "peak_rss_mib": peak_rss_mib(embed_pid)}
    with server(*CHAT[model], 8080, "--jinja", "-c", "4096", "--cache-ram", "0",
                "--ctx-checkpoints", "2") as (chat_url, chat_pid, revision):
        report["revision"] = revision
        answer("準備", [{"date": "2026-01-01", "text": "準備"}], chat_url)
        for split in splits:
            asked = [c for c in cases if c["split"] == split]
            correct, seconds, outcomes = [], [], Counter()
            for case in asked:
                started = time.perf_counter()
                try:
                    reply = answer(case["question"], found[case["id"]], chat_url)
                except LocalServerError as exc:  # e.g. a reply cut off; the user would see an error
                    reply = {"found": True, "answer": f"ERROR {exc}"}
                seconds.append(time.perf_counter() - started)
                correct.append(is_correct(case, reply))
                outcomes[outcome(case, reply)] += 1
                report["rows"].append({"id": case["id"], "correct": correct[-1], "found": reply["found"],
                                       "answer": reply["answer"], "notes": tops[case["id"]]})
            report["answers"][split] = {**share(correct), "by_kind": by_kind(asked, correct), "outcomes": dict(outcomes),
                                        "median_seconds": round(median(seconds), 2),
                                        "peak_rss_mib": peak_rss_mib(chat_pid)}
        report["reported"] = []
        for question, texts, accept in REPORTED:
            reply = answer(question, [{"date": f"2026-04-0{n}", "text": t} for n, t in enumerate(texts, 1)], chat_url)
            report["reported"].append({"question": question, "notes": len(texts), "answer": reply["answer"],
                                       "correct": is_correct({"kind": "wording", "accept": accept}, reply)})
    rows = report.pop("rows")
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    for row in rows:
        if not row["correct"]:
            print("WRONG", json.dumps(row, ensure_ascii=False))
    Path(output).write_text(json.dumps({**report, "rows": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--model", choices=CHAT, default="qwen3.5-2b")
    parser.add_argument("--splits", nargs="+", choices=("dev", "test", "final"), default=["final"])
    args = parser.parse_args()
    run(args.output, args.model, args.splits)


if __name__ == "__main__":
    main()
