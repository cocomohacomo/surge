#!/usr/bin/env python3
"""Compare ways for one local model to answer questions over records larger than its context.

`run` measures one method with one model, `summarize` compares the results.
Records and questions are synthetic (tools/thought_loop_corpus.py).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import (  # noqa: E402
    ANSWER_SCHEMA, ANSWER_SYSTEM, LocalChatModel, ThoughtLoop, as_answer)
from surge_adapter.thought_memory import ThoughtMemory  # noqa: E402
from thought_loop_corpus import build  # noqa: E402

PORT = 8099
MODELS = {
    "lfm3-1.7b": {"repo": "LiquidAI/LFM3-1.7B-GGUF", "file": "LFM3-1.7B-Q4_K_M.gguf"},
    "qwen3.5-2b": {"repo": "unsloth/Qwen3.5-2B-GGUF", "file": "Qwen3.5-2B-Q4_K_M.gguf"},
    "qwen3.5-4b": {"repo": "unsloth/Qwen3.5-4B-GGUF", "file": "Qwen3.5-4B-Q4_K_M.gguf"},
    "gpt-oss-20b": {"repo": "ggml-org/gpt-oss-20b-GGUF", "file": "gpt-oss-20b-MXFP4.gguf",
                    "template": {"reasoning_effort": "medium"}, "reasoning_tokens": 3000},
}
# context: tokens the server may hold; window: characters of records placed in one prompt
METHODS = {
    "tail": {"context": 4096, "window": 3600},      # newest records only
    "search": {"context": 4096, "window": 3600},    # best matches, one call
    "search_quote": {"context": 4096, "window": 3600, "quote": True},  # quotes the facts before answering
    "loop_plain": {"context": 4096},                # loop, but the model settles the answer
    "loop_surge": {"context": 4096},
    "full": {"context": 32768, "window": None},     # everything in one long prompt
}


class PlainNotesLoop(ThoughtLoop):
    """Ablation: the same steps, but the model settles the answer from the notes by itself."""

    def _answer(self, question, steps, value):
        return self._word(question, steps)


QUOTE_SYSTEM = ANSWER_SYSTEM.replace("answer には", "先に quotes に関係するメモの内容を書き出します。answer には")
for _answer, _quotes in (("上野さん", '"4/2 青木さん","6/1 上野さんに代わった"'), ("9月3日", '"4/2 発表会は9月3日"'), ("なし", "")):
    QUOTE_SYSTEM = QUOTE_SYSTEM.replace(f'{{"answer":"{_answer}"}}', f'{{"quotes":[{_quotes}],"answer":"{_answer}"}}')
QUOTE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["quotes", "answer"],
    "properties": {"quotes": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 40}},
                   **ANSWER_SCHEMA["properties"]}}


def line(record):
    return f"- [{record['date']}] {record['text']}"


def one_call(model, memory, question, method):
    window = METHODS[method]["window"]
    keys = sorted(memory.records)
    if window is not None:
        order = memory.search(question) if method.startswith("search") else keys[::-1]
        chosen, used = [], 0
        for key in order:
            used += len(line(memory.records[key]))
            if used > window:
                break
            chosen.append(key)
        keys = sorted(chosen)
    text = "\n".join(line(memory.records[k]) for k in keys)
    quote = METHODS[method].get("quote")
    return as_answer(model.complete(
        QUOTE_SYSTEM if quote else ANSWER_SYSTEM, f"情報:\n{text}\n質問: {question}",
        QUOTE_SCHEMA if quote else ANSWER_SCHEMA, 600 if quote else 200))


# --- scoring ---------------------------------------------------------------

def mentions(answer, value):
    """True when value occurs in answer and is not part of a longer number."""
    def clean(text):
        return re.sub(r"[\s,]", "", unicodedata.normalize("NFKC", text))
    pattern = re.escape(clean(value))
    pattern = (r"(?<!\d)" if value[0].isdigit() else "") + pattern + (r"(?!\d)" if value[-1].isdigit() else "")
    return re.search(pattern, clean(answer)) is not None


def correct(case, reply):
    if case["accept"] is None:
        return reply["found"] is False
    return (reply["found"] is True and any(mentions(reply["answer"], v) for v in case["accept"])
            and not any(mentions(reply["answer"], v) for v in case["forbid"]))


def wilson(hits, n, z=1.959964):
    p, d = hits / n, 1 + z * z / n
    middle = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(middle - half, 3), round(middle + half, 3)]


def mcnemar(a, b):
    """Exact two-sided test on the questions where exactly one method is right."""
    first = sum(x and not y for x, y in zip(a, b))
    second = sum(y and not x for x, y in zip(a, b))
    n = first + second
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(min(first, second) + 1)) / 2 ** n) if n else 1.0


# --- measurement -----------------------------------------------------------

class ReasoningModel(LocalChatModel):
    """Reference model that thinks before answering, so it needs a larger reply budget."""
    reasoning_tokens = 0

    def complete(self, system, user, schema, max_tokens):
        return super().complete(system, user, schema, max_tokens + self.reasoning_tokens)


def serve(model_path, context):
    threads = os.environ.get("SURGE_MODEL_THREADS", "4")
    server = subprocess.Popen([
        os.environ.get("LLAMA_SERVER", "llama-server"), "-m", model_path, "--host", "127.0.0.1",
        "--port", str(PORT), "-c", str(context), "-np", "1", "--threads", threads, "--jinja", "--cache-ram", "0"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(600):
        if server.poll() is not None:
            raise RuntimeError(f"llama-server exited with {server.returncode}")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).read()
            return server
        except OSError:
            time.sleep(1)
    server.kill()
    raise RuntimeError("llama-server did not become ready")


def peak_rss_mib(pid):
    for row in Path(f"/proc/{pid}/status").read_text().splitlines():
        if row.startswith("VmHWM:"):
            return round(int(row.split()[1]) / 1024)
    return None


def answer_all(model, method, split, seed):
    records, cases = build(split, seed)
    with tempfile.TemporaryDirectory() as folder, SemanticCoreBridge(Path(folder) / "memory.sgj") as core:
        memory = ThoughtMemory(core)
        memory.add_records(records)
        loop = {"loop_plain": PlainNotesLoop, "loop_surge": ThoughtLoop}.get(method)
        for case in cases:
            first, started, trace, error = len(model.calls), time.perf_counter(), None, None
            try:
                if loop:
                    reply = loop(model, memory).run(case["question"])
                else:
                    reply = one_call(model, memory, case["question"], method)
            except ValueError as exc:  # truncated reply: counts as a wrong answer
                reply, error = {"found": None, "answer": ""}, str(exc)
            seconds = time.perf_counter() - started
            if loop:
                run = memory.run_id(case["question"])
                trace = [{"ask": s["ask"], "about": s["about"], "pick": s["pick"], "findings": [
                    f"{f['date']} {f['value']}{'' if f['current'] else ' (old)'}"
                    for f in memory.findings(s["id"])]} for s in memory.steps(run)]
            calls = model.calls[first:]
            yield {"id": case["id"], "kind": case["kind"], "question": case["question"],
                   "accept": case["accept"], "found": reply["found"], "answer": reply["answer"],
                   "correct": correct(case, reply), "seconds": round(seconds, 2), "calls": len(calls),
                   "prompt_tokens": sum(c.get("prompt_n", 0) + c.get("cache_n", 0) for c in calls),
                   "evaluated_tokens": sum(c.get("prompt_n", 0) for c in calls),
                   "generated_tokens": sum(c.get("predicted_n", 0) for c in calls),
                   "trace": trace, "replies": [c["reply"] for c in calls], "error": error}


def run(name, method, split, seeds, output):
    from huggingface_hub import HfApi, hf_hub_download
    spec = MODELS[name]
    revision = HfApi().model_info(spec["repo"]).sha
    path = hf_hub_download(spec["repo"], spec["file"], revision=revision)
    model = ReasoningModel(f"http://127.0.0.1:{PORT}", 3600.0, spec.get("template", {"enable_thinking": False}))
    model.reasoning_tokens = spec.get("reasoning_tokens", 0)
    server, rows = serve(path, METHODS[method]["context"]), []
    try:
        for seed in seeds:
            for row in answer_all(model, method, split, seed):
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
        rss = peak_rss_mib(server.pid)
    finally:
        server.terminate()
        server.wait(timeout=60)
    Path(output).write_text(json.dumps({
        "model": name, "method": method, "split": split, "seeds": seeds, **METHODS[method],
        "revision": revision, "peak_rss_mib": rss, "rows": rows}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")


def summarize(output, paths):
    results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    kinds = list(dict.fromkeys(r["kind"] for r in results[0]["rows"]))
    by_key = {(r["model"], r["method"]): r for r in results}
    ids = [row["id"] for row in results[0]["rows"]]
    table = []
    for (model, method), result in sorted(by_key.items()):
        rows = result["rows"]
        if [row["id"] for row in rows] != ids:
            raise ValueError(f"{model}/{method}: question coverage mismatch")
        hits = [row["correct"] for row in rows]
        entry = {"model": model, "method": method, "correct": sum(hits), "questions": len(hits),
                 "ci95": wilson(sum(hits), len(hits)),
                 "by_kind": {k: sum(r["correct"] for r in rows if r["kind"] == k) for k in kinds},
                 "median_seconds": median(r["seconds"] for r in rows),
                 "mean_calls": round(sum(r["calls"] for r in rows) / len(rows), 1),
                 "mean_evaluated_tokens": round(sum(r["evaluated_tokens"] for r in rows) / len(rows)),
                 "mean_generated_tokens": round(sum(r["generated_tokens"] for r in rows) / len(rows)),
                 "peak_rss_mib": result["peak_rss_mib"]}
        loop = by_key.get((model, "loop_surge"))
        if loop and method != "loop_surge":
            entry["p_vs_loop_surge"] = round(mcnemar([r["correct"] for r in loop["rows"]], hits), 4)
        table.append(entry)
    Path(output).write_text(json.dumps(table, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("| model | method | correct | 95% CI | " + " | ".join(kinds) + " | s/question | calls | read | written | MiB |")
    print("|" + " --- |" * (9 + len(kinds)))
    for e in table:
        print(f"| {e['model']} | {e['method']} | {e['correct']}/{e['questions']} | {e['ci95']} | "
              + " | ".join(str(e["by_kind"][k]) for k in kinds)
              + f" | {e['median_seconds']} | {e['mean_calls']} | {e['mean_evaluated_tokens']}"
              + f" | {e['mean_generated_tokens']} | {e['peak_rss_mib']} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("run")
    one.add_argument("model", choices=MODELS)
    one.add_argument("method", choices=METHODS)
    one.add_argument("output")
    one.add_argument("--split", choices=("dev", "test"), default="dev")
    one.add_argument("--seeds", type=int, nargs="+", default=[0])
    many = commands.add_parser("summarize")
    many.add_argument("output")
    many.add_argument("inputs", nargs="+")
    args = parser.parse_args()
    if args.command == "run":
        run(args.model, args.method, args.split, args.seeds, args.output)
    else:
        summarize(args.output, args.inputs)


if __name__ == "__main__":
    main()
