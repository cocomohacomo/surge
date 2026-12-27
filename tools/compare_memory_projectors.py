#!/usr/bin/env python3
"""Compare ways to place Japanese memory items into existing clusters on CPU.

Every method sees the same clusters and cases. `run` measures one method,
`summarize` adds a lexical baseline and reports uncertainty across methods.
The corpus is synthetic and its labels are not independently adjudicated.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import subprocess
import time
import urllib.request
from pathlib import Path
from statistics import median

CORPUS = Path(__file__).resolve().parents[1] / "tests/fixtures/semantic/memory_projection_ja_v0.1.json"
THREADS = int(os.environ.get("SURGE_MODEL_THREADS", "4"))
CONTEXT_TOKENS = 4096
FOLDS = 5

METHODS = {
    "ruri-v3-30m": {"kind": "embedding", "repo": "cl-nagoya/ruri-v3-30m"},
    "qwen3-0.6b": {"kind": "llm", "repo": "gvij/qwen3-0.6b-gguf", "file": "qwen3-0.6b-q4_k_m.gguf"},
    "lfm2.5-1.2b-jp": {"kind": "llm", "repo": "LiquidAI/LFM2.5-1.2B-JP-GGUF", "file": "LFM2.5-1.2B-JP-Q4_K_M.gguf"},
    "lfm3-1.7b": {"kind": "llm", "repo": "LiquidAI/LFM3-1.7B-GGUF", "file": "LFM3-1.7B-Q4_K_M.gguf"},
    "qwen3.5-2b": {"kind": "llm", "repo": "unsloth/Qwen3.5-2B-GGUF", "file": "Qwen3.5-2B-Q4_K_M.gguf"},
}


def load_corpus(path=CORPUS):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cluster_texts(cluster):
    return [f"{cluster['name']}: {cluster['description']}", *cluster["members"]]


# --- scoring ---------------------------------------------------------------

def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def centroid(vectors):
    mean = [sum(column) / len(vectors) for column in zip(*vectors)]
    norm = math.sqrt(dot(mean, mean)) or 1.0
    return [value / norm for value in mean]


def bigrams(text):
    return {text[i:i + 2] for i in range(len(text) - 1)}


def lexical_rows(corpus):
    """Share of the item's character bigrams that occur in the cluster text."""
    vocab = {c["id"]: set().union(*(bigrams(t) for t in cluster_texts(c))) for c in corpus["clusters"]}
    rows = []
    for case in corpus["cases"]:
        grams = bigrams(case["information"])
        rows.append({"id": case["id"], "scores": {
            key: len(grams & known) / max(1, len(grams)) for key, known in vocab.items()}})
    return rows


def best(scores):
    return max(scores.items(), key=lambda item: item[1])


def best_threshold(rows, expected):
    """Threshold that maximises accuracy; ties go to the lowest threshold."""
    tops = [best(row["scores"]) for row in rows]
    values = sorted({score for _, score in tops})
    cuts = [-math.inf] + [(a + b) / 2 for a, b in zip(values, values[1:])] + [math.inf]

    def hits(cut):
        return sum((target if score >= cut else None) == expected[row["id"]]
                   for row, (target, score) in zip(rows, tops))
    return max(cuts, key=lambda cut: (hits(cut), -cut))


def threshold_predictions(rows, corpus):
    """Cross-validate the no-candidate threshold so no case tunes its own answer."""
    expected = {case["id"]: case["expected_target"] for case in corpus["cases"]}
    fold = {}
    seen = {}
    for case in corpus["cases"]:  # stratified by kind
        seen[case["kind"]] = seen.get(case["kind"], -1) + 1
        fold[case["id"]] = seen[case["kind"]] % FOLDS
    predictions = {}
    for index in range(FOLDS):
        cut = best_threshold([r for r in rows if fold[r["id"]] != index], expected)
        for row in rows:
            if fold[row["id"]] == index:
                target, score = best(row["scores"])
                predictions[row["id"]] = target if score >= cut else None
    return predictions


def wilson(successes, total, z=1.959964):
    if not total:
        return [0.0, 1.0]
    p, d = successes / total, 1 + z * z / total
    middle = (p + z * z / (2 * total)) / d
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / d
    return [round(middle - half, 3), round(middle + half, 3)]


def mcnemar_p(correct_a, correct_b):
    """Exact two-sided test on the cases where exactly one method is right."""
    only_a = sum(a and not b for a, b in zip(correct_a, correct_b))
    only_b = sum(b and not a for a, b in zip(correct_a, correct_b))
    n = only_a + only_b
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(min(only_a, only_b) + 1)) / 2 ** n)


# --- measurement -----------------------------------------------------------

def peak_rss_mib(pid="self"):
    status = Path(f"/proc/{pid}/status")
    if not status.exists():  # not Linux
        return None
    for line in status.read_text().splitlines():
        if line.startswith("VmHWM:"):
            return round(int(line.split()[1]) / 1024)
    return None


def run_embedding(spec, revision, corpus):
    import torch
    from sentence_transformers import SentenceTransformer
    torch.set_num_threads(THREADS)
    model = SentenceTransformer(spec["repo"], revision=revision, device="cpu")

    def embed(text):  # the model card's prefix for topical classification
        return model.encode("トピック: " + text, normalize_embeddings=True).tolist()
    centers = {c["id"]: centroid([embed(t) for t in cluster_texts(c)]) for c in corpus["clusters"]}
    rows = []
    for case in corpus["cases"]:
        started = time.perf_counter()
        vector = embed(case["information"])
        scores = {key: dot(vector, center) for key, center in centers.items()}
        rows.append({"id": case["id"], "scores": scores, "seconds": time.perf_counter() - started})
    return rows, peak_rss_mib()


def system_prompt(corpus):
    lines = [f"- {c['id']}: {c['name']}（{c['description']}）例: {' '.join(c['members'])}"
             for c in corpus["clusters"]]
    return ("あなたはメモを整理する係です。新しいメモを、次の話題のうち最も関係が深い1つに分類します。"
            "どの話題にも当てはまらないメモは null にします。\n\n話題の一覧:\n" + "\n".join(lines) +
            '\n\n出力は {"target": 話題のID または null} のJSONだけです。')


def request_body(corpus, case):
    return {
        "messages": [{"role": "system", "content": system_prompt(corpus)},
                     {"role": "user", "content": "メモ: " + case["information"]}],
        "temperature": 0, "max_tokens": 32, "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": "target", "strict": True, "schema": {
            "type": "object", "additionalProperties": False, "required": ["target"],
            "properties": {"target": {"enum": [c["id"] for c in corpus["clusters"]] + [None]}}}}},
    }


def post(url, body, timeout=300):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def run_llm(spec, revision, corpus):
    from huggingface_hub import hf_hub_download
    model = hf_hub_download(spec["repo"], spec["file"], revision=revision)
    base = "http://127.0.0.1:8099"
    server = subprocess.Popen([
        os.environ.get("LLAMA_SERVER", "llama-server"), "-m", model, "--host", "127.0.0.1", "--port", "8099",
        "-c", str(CONTEXT_TOKENS), "-np", "1", "--threads", str(THREADS), "--jinja"])
    try:
        for _ in range(180):
            if server.poll() is not None:
                raise RuntimeError(f"llama-server exited with {server.returncode}")
            try:
                urllib.request.urlopen(base + "/health", timeout=2).read()
                break
            except OSError:
                time.sleep(1)
        else:
            raise RuntimeError("llama-server did not become ready")
        # Load the shared prompt once, as a long-running memory service would.
        post(base + "/v1/chat/completions", request_body(corpus, {"information": "準備"}))
        ids = {c["id"] for c in corpus["clusters"]} | {None}
        rows = []
        for case in corpus["cases"]:
            started = time.perf_counter()
            reply = post(base + "/v1/chat/completions", request_body(corpus, case))
            seconds = time.perf_counter() - started
            content = reply["choices"][0]["message"]["content"]
            value = json.loads(content)  # constrained decoding: failure is a harness error
            if set(value) != {"target"} or value["target"] not in ids:
                raise RuntimeError(f"invalid projection for {case['id']}: {content!r}")
            rows.append({"id": case["id"], "prediction": value["target"], "seconds": seconds})
        return rows, peak_rss_mib(server.pid)
    finally:
        server.terminate()
        server.wait(timeout=30)


def run(name, output):
    from huggingface_hub import HfApi
    spec, corpus = METHODS[name], load_corpus()
    revision = HfApi().model_info(spec["repo"]).sha
    runner = run_embedding if spec["kind"] == "embedding" else run_llm
    rows, rss = runner(spec, revision, corpus)
    Path(output).write_text(json.dumps({
        "method": name, **spec, "revision": revision, "corpus_id": corpus["corpus_id"],
        "threads": THREADS, "machine": platform.processor() or platform.machine(),
        "peak_rss_mib": rss, "rows": rows}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# --- summary ---------------------------------------------------------------

def evaluate(result, corpus):
    rows = result["rows"]
    by_id = {row["id"]: row for row in rows}
    if len(rows) != len(corpus["cases"]) or set(by_id) != {c["id"] for c in corpus["cases"]}:
        raise ValueError(f"{result['method']}: case coverage mismatch")
    scored = "scores" in rows[0]
    predictions = (threshold_predictions(rows, corpus) if scored
                   else {row["id"]: row["prediction"] for row in rows})
    correct = [predictions[c["id"]] == c["expected_target"] for c in corpus["cases"]]
    kinds = {}
    for case, hit in zip(corpus["cases"], correct):
        kinds.setdefault(case["kind"], []).append(hit)
    seconds = [row["seconds"] for row in rows if "seconds" in row]
    summary = {
        "method": result["method"], "correct": sum(correct), "cases": len(correct),
        "accuracy": round(sum(correct) / len(correct), 3), "ci95": wilson(sum(correct), len(correct)),
        "by_kind": {kind: f"{sum(hits)}/{len(hits)}" for kind, hits in kinds.items()},
        "median_seconds": round(median(seconds), 4) if seconds else None,
        "peak_rss_mib": result.get("peak_rss_mib"), "revision": result.get("revision"),
        "distinct_answers": len(set(predictions.values())),
    }
    if scored:  # ranking quality on its own, without the no-candidate decision
        placed = [c for c in corpus["cases"] if c["expected_target"] is not None]
        summary["top1_when_target_exists"] = "{}/{}".format(sum(
            best(by_id[c["id"]]["scores"])[0] == c["expected_target"] for c in placed), len(placed))
        summary["top3_when_target_exists"] = "{}/{}".format(sum(
            c["expected_target"] in sorted(by_id[c["id"]]["scores"], key=by_id[c["id"]]["scores"].get)[-3:]
            for c in placed), len(placed))
    return summary, correct, predictions


def summarize(paths, output):
    corpus = load_corpus()
    results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    results.append({"method": "lexical-bigram", "rows": lexical_rows(corpus)})
    evaluated = [evaluate(result, corpus) for result in results]
    evaluated.sort(key=lambda item: -item[0]["correct"])
    leader = evaluated[0]
    for summary, correct, _ in evaluated:
        summary["p_vs_best"] = round(mcnemar_p(leader[1], correct), 4)
    report = {
        "corpus_id": corpus["corpus_id"], "corpus_status": corpus["status"],
        "summaries": [item[0] for item in evaluated],
        "errors": {item[0]["method"]: [
            {"id": c["id"], "expected": c["expected_target"], "predicted": item[2][c["id"]]}
            for c, hit in zip(corpus["cases"], item[1]) if not hit] for item in evaluated},
    }
    text = json.dumps(report, ensure_ascii=False, indent=1)
    Path(output).write_text(text + "\n", encoding="utf-8")
    print(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("run")
    one.add_argument("method", choices=METHODS)
    one.add_argument("output")
    many = commands.add_parser("summarize")
    many.add_argument("output")
    many.add_argument("inputs", nargs="*")
    args = parser.parse_args()
    if args.command == "run":
        run(args.method, args.output)
    else:
        summarize(args.inputs, args.output)


if __name__ == "__main__":
    main()
