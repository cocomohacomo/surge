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
    BigramIndex, EmbeddingIndex, LongTermMemory, ServerEmbedder, _call, answer)
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402

FIXTURES = ROOT / "tests/fixtures/semantic"
THREADS = os.environ.get("SURGE_MODEL_THREADS", "4")
EMBEDDING = ("keisuke-miyako/ruri-v3-30m-gguf-q8_0", None)
CHAT = {"qwen3.5-2b": ("unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf"),
        "lfm3-1.7b": ("LiquidAI/LFM3-1.7B-GGUF", "LFM3-1.7B-Q4_K_M.gguf")}


def load(split=None):
    """Return ({note id: text}, questions)."""
    questions = json.loads((FIXTURES / "memory_questions_ja_v0.1.json").read_text(encoding="utf-8"))
    corpus = json.loads((FIXTURES / questions["notes_from"]).read_text(encoding="utf-8"))
    notes = {f"{c['id']}:{n}": text for c in corpus["clusters"] for n, text in enumerate(c["members"], 1)}
    notes.update((case["id"], case["information"]) for case in corpus["cases"])
    return notes, [c for c in questions["cases"] if split in (None, c["split"])]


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


# --- answer formats under comparison ----------------------------------------

BASE = "あなたは利用者のメモをもとに質問に答える係です。渡されたメモだけを根拠にします。"
SAME = "言葉が違っても、「車の修理代」と「自動車の整備費」のように意味が同じなら答えとみなします。"
NOTE = ("まず note に、質問の答えが書かれているメモの番号を入れます。" + SAME +
        "話題が近くても、聞かれていること（日付、金額、名前など）そのものが書かれていなければ、note を 0 にします。"
        "次に answer に、そのメモから答えだけを短く書きます。note が 0 なら answer は空にします。")
ASKED = "最初に asked に、質問が何を聞いているかを短く書きます（例: 会議の開始時刻、担当者の名前）。"
VERIFY = ("メモと質問と答えの組を確認する係です。答えがメモに書かれていて、質問が聞いていることに"
          "ちゃんと答えているときだけ ok を true にします。" + SAME)


def chat(url, system, user, properties):
    schema = {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}
    reply = _call(url + "/v1/chat/completions", {
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0, "max_tokens": 250, "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}})
    return json.loads(reply["choices"][0]["message"]["content"])


def numbered(asked=False, verify=False):
    def ask(question, notes, url):
        lines = "\n".join(f"{n}. [{note['date']}] {note['text']}" for n, note in enumerate(notes, 1))
        fields = {"note": {"enum": list(range(len(notes) + 1))}, "answer": {"type": "string", "maxLength": 200}}
        if asked:
            fields = {"asked": {"type": "string", "maxLength": 30}, **fields}
        reply = chat(url, BASE + (ASKED + NOTE.replace("まず", "次に", 1) if asked else NOTE),
                     f"メモ:\n{lines}\n\n質問: {question}", fields)
        found = bool(reply["note"] and reply["answer"].strip())
        if found and verify:
            text = notes[reply["note"] - 1]["text"]
            found = chat(url, VERIFY, f"メモ: {text}\n質問: {question}\n答え: {reply['answer']}",
                         {"ok": {"type": "boolean"}})["ok"]
        return {**reply, "found": found}
    return ask


FORMATS = {"found_first": answer, "note_first": numbered(), "note_verify": numbered(verify=True),
           "asked_note": numbered(asked=True), "asked_verify": numbered(asked=True, verify=True)}


def run(output, model, split, formats):
    notes, cases = load(split)
    ids = {text: key for key, text in notes.items()}
    assert len(ids) == len(notes)
    report = {"split": split, "notes": len(notes), "retrieval": {}, "model": model, "answers": {}, "rows": []}
    placed = [c for c in cases if c["notes"]]
    hits = {}
    with tempfile.TemporaryDirectory() as folder, \
            server(*EMBEDDING, 8081, "--embeddings", "--pooling", "mean", "-c", "2048", "-ub", "2048",
                   "-b", "2048") as (embed_url, embed_pid, revision):
        store = Path(folder) / "memory.journal"
        with SemanticCoreBridge(store) as core:
            LongTermMemory(core).add_records([{"date": "2026-01-01", "text": t} for t in notes.values()])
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
            hits[name] = [any(ids[n["text"]] in c["notes"] for n in found[c["id"]]) for c in placed]
            report["retrieval"][name] = {
                "top1": share([bool(found[c["id"]]) and ids[found[c["id"]][0]["text"]] in c["notes"] for c in placed]),
                "top3": share(hits[name]), "top3_by_kind": by_kind(placed, hits[name]),
                "median_seconds": round(median(seconds), 4),
                "top3_misses": [c["id"] for c, hit in zip(placed, hits[name]) if not hit]}
        report["embedding_model"] = {"repo": EMBEDDING[0], "revision": revision, "peak_rss_mib": peak_rss_mib(embed_pid)}
    report["retrieval_top3_p"] = mcnemar_p(hits["bigram"], hits["embedding"])
    with server(*CHAT[model], 8080, "--jinja", "-c", "4096", "--cache-ram", "0",
                "--ctx-checkpoints", "2") as (chat_url, chat_pid, revision):
        report["revision"] = revision
        for name in formats:
            ask = FORMATS[name]
            ask("準備", [{"date": "2026-01-01", "text": "準備"}], chat_url)
            correct, seconds = [], []
            for case in cases:
                started = time.perf_counter()
                reply = ask(case["question"], found[case["id"]], chat_url)
                seconds.append(time.perf_counter() - started)
                correct.append(is_correct(case, reply))
                report["rows"].append({"format": name, "id": case["id"], "correct": correct[-1], **reply,
                                       "notes": [ids[n["text"]] for n in found[case["id"]]]})
            report["answers"][name] = {**share(correct), "by_kind": by_kind(cases, correct),
                                       "median_seconds": round(median(seconds), 2),
                                       "peak_rss_mib": peak_rss_mib(chat_pid)}
    rows = report.pop("rows")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    for row in rows:
        if not row["correct"]:
            print("WRONG", json.dumps(row, ensure_ascii=False))
    Path(output).write_text(json.dumps({**report, "rows": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--model", choices=CHAT, default="qwen3.5-2b")
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--formats", nargs="*", choices=FORMATS, default=list(FORMATS))
    args = parser.parse_args()
    run(args.output, args.model, args.split, args.formats)


if __name__ == "__main__":
    main()
