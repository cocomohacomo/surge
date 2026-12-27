"""Durable working memory for a small-context LLM, stored in the SURGE Core.

Source records are EVIDENCE. Each thinking step is a QUESTION with one ASPECT
(OPEN until its records have been read). What the model reads out of a record is
a CLAIM that references that record, and a newer value SUPERSEDES an older one.
Everything is committed to the EventJournal, so a run survives a restart.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from typing import Any

from surge_adapter.context_retrieval import ContextRetriever
from surge_adapter.semantic_core_bridge import SemanticCoreBridge

MODES = ("latest", "history", "all")


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).lower()


def _grams(text: str) -> list[str]:
    value = normalize(text)
    return [value[i:i + 2] for i in range(len(value) - 1)] or [value]


class BigramIndex:
    """BM25 over character bigrams; needs no Japanese tokenizer or model."""

    def __init__(self) -> None:
        self._docs: dict[str, Counter[str]] = {}
        self._frequency: Counter[str] = Counter()
        self._length = 0

    def add(self, key: str, text: str) -> None:
        grams = Counter(_grams(text))
        self._docs[key] = grams
        self._frequency.update(grams.keys())
        self._length += sum(grams.values())

    def rank(self, query: str) -> list[str]:
        if not self._docs:
            return []
        average = self._length / len(self._docs)
        weights = {}
        for gram in set(_grams(query)):
            n = self._frequency[gram]
            if n:
                weights[gram] = math.log(1 + (len(self._docs) - n + .5) / (n + .5))
        scored = []
        for key, grams in self._docs.items():
            size = 1.2 * (.25 + .75 * sum(grams.values()) / average)
            score = sum(w * grams[g] * 2.2 / (grams[g] + size) for g, w in weights.items() if g in grams)
            if score > 0:
                scored.append((-score, key))
        return [key for _, key in sorted(scored)]


class ThoughtMemory:
    def __init__(self, core: SemanticCoreBridge):
        self._core = core
        self._retriever = ContextRetriever(core)
        self.records: dict[str, dict[str, str]] = {}
        self._index = BigramIndex()
        for item in self._retriever.search_all("*", kinds=["EVIDENCE"])["items"]:
            if item["id"].startswith("record/"):
                self._remember(item["id"], json.loads(item["content"]))

    def _remember(self, key: str, record: dict[str, str]) -> None:
        self.records[key] = record
        self._index.add(key, record["text"])

    def _commit(self, key: str, nodes: list[dict[str, Any]], relations=()) -> None:
        self._core.apply_semantic_delta({
            "delta_id": "delta/" + key, "idempotency_key": "idem/" + key,
            "expected_state_version": self._core.state_version,
            "nodes": nodes, "relations": list(relations)})

    # --- source records ------------------------------------------------------

    def add_records(self, records: list[dict[str, str]]) -> int:
        """Store {"date": "YYYY-MM-DD", "text": ...} records; repeats are ignored."""
        fresh = {}
        for record in records:
            value = {"date": record["date"], "text": record["text"]}
            digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]
            key = f"record/{value['date']}/{digest}"
            if key not in self.records:
                fresh[key] = value
        if fresh:
            batch = hashlib.sha256("".join(sorted(fresh)).encode()).hexdigest()[:24]
            self._commit("records/" + batch, [
                {"id": key, "kind": "EVIDENCE", "content": json.dumps(value, ensure_ascii=False)}
                for key, value in fresh.items()])
            for key, value in fresh.items():
                self._remember(key, value)
        return len(fresh)

    def search(self, query: str) -> list[str]:
        return self._index.rank(query)

    # --- thinking steps ------------------------------------------------------

    def run_id(self, question: str) -> str:
        """The same question over the same records resumes; new records start afresh."""
        seen = hashlib.sha256("".join(sorted(self.records)).encode()).hexdigest()
        return "thought/" + hashlib.sha256((normalize(question) + seen).encode()).hexdigest()[:24]

    def _nodes(self, prefix: str, kind: str) -> list[dict[str, Any]]:
        items = self._retriever.search_all(prefix, kinds=[kind])["items"]
        return sorted((i for i in items if i["id"].startswith(prefix)), key=lambda i: i["id"])

    def steps(self, run: str) -> list[dict[str, Any]]:
        status = {a["id"]: a["status"] for a in self._nodes(run + "/step/", "QUESTION_ASPECT")}
        return [{"id": q["id"], "read": status.get(q["id"] + "/aspect") == "RESOLVED",
                 **json.loads(q["content"])} for q in self._nodes(run + "/step/", "QUESTION")]

    def add_step(self, run: str, number: int, step: dict[str, Any]) -> str:
        if step["mode"] not in MODES:
            raise ValueError("THOUGHT_MODE_INVALID")
        key = f"{run}/step/{number:02d}"
        self._commit(key, [
            {"id": key, "kind": "QUESTION", "content": json.dumps(step, ensure_ascii=False)},
            {"id": key + "/aspect", "kind": "QUESTION_ASPECT", "content": step["question"],
             "references": [key]},
            {"id": key + "/topic", "kind": "CLUSTER", "content": step["question"]}])
        return key

    def add_findings(self, step: str, findings: list[dict[str, str]]) -> None:
        """Commit one CLAIM per finding, then close the step.

        In "latest" mode the newest finding supersedes every older one, so the
        Core, not the model, decides which value is current.
        """
        mode = next(s["mode"] for s in self.steps(step.rsplit("/step/", 1)[0]) if s["id"] == step)
        ordered = sorted(findings, key=lambda f: f["record"])
        nodes, relations = [], []
        for number, finding in enumerate(ordered):
            claim = f"{step}/claim/{number:03d}"
            nodes.append({"id": claim, "kind": "CLAIM", "references": [finding["record"]],
                          "content": json.dumps({"value": finding["value"]}, ensure_ascii=False)})
            relations.append({"id": claim + "/about", "kind": "ABOUT",
                              "from": claim, "to": step + "/topic"})
        if mode == "latest":
            for number in range(len(ordered) - 1):
                relations.append({"id": f"{step}/supersedes/{number:03d}", "kind": "SUPERSEDES",
                                  "from": nodes[-1]["id"], "to": nodes[number]["id"]})
        if nodes and not self.findings(step):  # a crash may have left them committed
            self._commit(step + "/findings", nodes, relations)
        self._core.set_question_aspect_status(step + "/aspect", "RESOLVED")

    def findings(self, step: str) -> list[dict[str, Any]]:
        """Oldest first, each with its source record and Core claim status."""
        result = []
        for claim in self._nodes(step + "/claim/", "CLAIM"):
            record = claim["references"][0]
            result.append({"value": json.loads(claim["content"])["value"], "record": record,
                           "date": self.records[record]["date"],
                           "current": claim["claim_status"] == "ACTIVE"})
        return result

    # --- final answer --------------------------------------------------------

    def answer(self, run: str) -> dict[str, Any] | None:
        found = self._nodes(run + "/answer", "EVIDENCE")
        return json.loads(found[0]["content"]) if found else None

    def add_answer(self, run: str, answer: dict[str, Any]) -> None:
        self._commit(run + "/answer", [{"id": run + "/answer", "kind": "EVIDENCE",
                                        "content": json.dumps(answer, ensure_ascii=False)}])
