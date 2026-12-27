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
from contextlib import contextmanager
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from compare_memory_projectors import mcnemar_p, peak_rss_mib, wilson  # noqa: E402
from surge_adapter.long_term_memory import (  # noqa: E402
    BigramIndex, EmbeddingIndex, HybridIndex, LongTermMemory, ServerEmbedder, answer)
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/semantic"
THREADS = os.environ.get("SURGE_MODEL_THREADS", "4")
EMBEDDING = ("keisuke-miyako/ruri-v3-30m-gguf-q8_0", None)
CHAT = {"qwen3.5-2b": ("unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf"),
        "lfm3-1.7b": ("LiquidAI/LFM3-1.7B-GGUF", "LFM3-1.7B-Q4_K_M.gguf")}


def load():
    """Return ({note id: text}, questions)."""
    questions = json.loads((FIXTURES / "memory_questions_ja_v0.1.json").read_text(encoding="utf-8"))
    corpus = json.loads((FIXTURES / questions["notes_from"]).read_text(encoding="utf-8"))
    notes = {f"{c['id']}:{n}": text for c in corpus["clusters"] for n, text in enumerate(c["members"], 1)}
    notes.update((case["id"], case["information"]) for case in corpus["cases"])
    return notes, questions["cases"]


def is_correct(case, reply):
    if case["kind"] == "none":
        return not reply["found"]
    text = "".join(unicodedata.normalize("NFKC", reply["answer"]).split())
    return reply["found"] and any(unicodedata.normalize("NFKC", a) in text for a in case["accept"])


@contextmanager
def server(repo, filename, port, *options):
    from huggingface_hub import HfApi, hf_hub_download
    info = HfApi().model_info(repo)
    if filename is None:
        filename, = [f.rfilename for f in info.siblings if f.rfilename.endswith(".gguf")]
    process = subprocess.Popen([
        os.environ.get("LLAMA_SERVER", "llama-server"), "-m", hf_hub_download(repo, filename, revision=info.sha),
        "--host", "127.0.0.1", "--port", str(port), "-np", "1", "--threads", THREADS, *options])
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


def share(hits):
    return {"correct": sum(hits), "cases": len(hits), "ci95": wilson(sum(hits), len(hits))}


def by_kind(cases, hits):
    kinds = {}
    for case, hit in zip(cases, hits):
        kinds.setdefault(case["kind"], []).append(hit)
    return {kind: f"{sum(h)}/{len(h)}" for kind, h in kinds.items()}


def run(output, models):
    notes, cases = load()
    ids = {text: key for key, text in notes.items()}
    assert len(ids) == len(notes)
    report = {"notes": len(notes), "retrieval": {}, "answers": {}, "rows": []}
    top3 = {}
    placed = [c for c in cases if c["notes"]]
    with tempfile.TemporaryDirectory() as folder, \
            server(*EMBEDDING, 8081, "--embeddings", "--pooling", "mean", "-c", "2048", "-ub", "2048",
                   "-b", "2048") as (embed_url, embed_pid, revision):
        embedder = ServerEmbedder(embed_url)
        cache = Path(folder) / "vectors.sqlite"
        methods = {"bigram": BigramIndex(), "embedding": EmbeddingIndex(embedder, cache),
                   "hybrid": HybridIndex(BigramIndex(), EmbeddingIndex(embedder))}
        for name, index in methods.items():
            with SemanticCoreBridge(Path(folder) / f"{name}.journal") as core:
                LongTermMemory(core).add_records([{"date": "2026-01-01", "text": t} for t in notes.values()])
            with SemanticCoreBridge(Path(folder) / f"{name}.journal") as core:  # as after a restart
                memory = LongTermMemory(core, index)
                started = time.perf_counter()
                memory.search("準備")
                build = time.perf_counter() - started
                seconds, found = [], {}
                for case in cases:
                    started = time.perf_counter()
                    found[case["id"]] = memory.search(case["question"])
                    seconds.append(time.perf_counter() - started)
            top3[name] = found
            first = [ids[found[c["id"]][0]["text"]] in c["notes"] if found[c["id"]] else False for c in placed]
            third = [any(ids[n["text"]] in c["notes"] for n in found[c["id"]]) for c in placed]
            report["retrieval"][name] = {
                "top1": share(first), "top3": share(third), "top3_by_kind": by_kind(placed, third),
                "first_search_seconds": round(build, 3), "median_seconds": round(median(seconds), 4),
                "top3_misses": [c["id"] for c, hit in zip(placed, third) if not hit], "_hits": third}
        report["embedding_model"] = {"repo": EMBEDDING[0], "revision": revision,
                                     "peak_rss_mib": peak_rss_mib(embed_pid)}
    hits = {name: value.pop("_hits") for name, value in report["retrieval"].items()}
    report["retrieval_top3_p"] = {f"{a} vs {b}": round(mcnemar_p(hits[a], hits[b]), 4)
                                  for a, b in (("bigram", "embedding"), ("bigram", "hybrid"), ("embedding", "hybrid"))}
    for model in models:
        with server(*CHAT[model], 8080, "--jinja", "-c", "4096") as (chat_url, chat_pid, revision):
            answer("準備", [{"date": "2026-01-01", "text": "準備"}], chat_url)
            result = {"revision": revision}
            for name, found in top3.items():
                correct, seconds = [], []
                for case in cases:
                    started = time.perf_counter()
                    reply = answer(case["question"], found[case["id"]], chat_url)
                    seconds.append(time.perf_counter() - started)
                    correct.append(is_correct(case, reply))
                    report["rows"].append({"model": model, "retrieval": name, "id": case["id"],
                                           "correct": correct[-1], **reply,
                                           "notes": [ids[n["text"]] for n in found[case["id"]]]})
                result[name] = {**share(correct), "by_kind": by_kind(cases, correct),
                                "median_seconds": round(median(seconds), 2)}
            result["peak_rss_mib"] = peak_rss_mib(chat_pid)
            report["answers"][model] = result
    text = json.dumps(report, ensure_ascii=False, indent=1)
    Path(output).write_text(text + "\n", encoding="utf-8")
    print(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--models", nargs="*", choices=CHAT, default=list(CHAT))
    args = parser.parse_args()
    run(args.output, args.models)


if __name__ == "__main__":
    main()
