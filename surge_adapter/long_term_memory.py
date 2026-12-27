"""Long-term memory for a small local LLM.

Notes are kept in the SURGE Core journal and survive a restart. For each
question the few most related notes are found and handed to the model in one
short call, so the prompt stays small however many notes there are.

Embedding vectors are a cache beside the journal. They can be deleted at any
time and are rebuilt from the notes.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import unicodedata
import urllib.error
import urllib.request
from array import array
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from surge_adapter.context_retrieval import ContextRetriever
from surge_adapter.memory_changes import CONFLICT, ChangeLog, save_changes
from surge_adapter.semantic_core_bridge import SemanticCoreBridge

COMMIT_NOTES = 500  # the Core limits how many nodes one transaction may hold
EMBED_BATCH = 32

ANSWER_SYSTEM = (
    "あなたは利用者のメモをもとに質問に答える係です。渡されたメモだけを根拠にします。"
    "日付の新しいメモが古いメモを上書きします。"
    "答えがメモの中にあれば found を true にし、answer に答えだけを短く書きます。"
    "関係のあるメモでも、質問の答えそのものが書かれていなければ found を false にします。")
ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["found", "answer"],
    "properties": {"found": {"type": "boolean"}, "answer": {"type": "string", "maxLength": 200}}}


class LocalServerError(RuntimeError):
    """A local model server is not running or refused the request."""


def _call(url: str, body: dict[str, Any] | None = None, timeout: float = 300.0) -> dict[str, Any]:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise LocalServerError(f"{url}: {exc.code} {exc.read(300).decode('utf-8', 'replace')}") from exc
    except OSError as exc:
        raise LocalServerError(f"{url}: {exc}") from exc


# --- finding related notes -------------------------------------------------

class Embedder(Protocol):
    name: str  # vectors from different names are never mixed

    def documents(self, texts: list[str]) -> list[list[float]]: ...
    def query(self, text: str) -> list[float]: ...


class ServerEmbedder:
    """Ruri v3 behind a local OpenAI-compatible server (llama-server --embeddings)."""

    def __init__(self, base_url: str = "http://127.0.0.1:8081"):
        self.base_url = base_url.rstrip("/")
        self.name = "ruri-v3-prefix:" + str(_call(self.base_url + "/v1/models")["data"][0]["id"])

    def _embed(self, texts: list[str]) -> list[list[float]]:
        reply = _call(self.base_url + "/v1/embeddings", {"input": texts})
        rows = sorted(reply["data"], key=lambda row: row["index"])
        if len(rows) != len(texts):
            raise LocalServerError("embedding count does not match the input")
        return [row["embedding"] for row in rows]

    def documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(["検索文書: " + text for text in texts])

    def query(self, text: str) -> list[float]:
        return self._embed(["検索クエリ: " + text])[0]


def _unit(vector: list[float]) -> array:
    norm = math.sqrt(sum(x * x for x in vector))
    if not norm or not math.isfinite(norm):
        raise LocalServerError("embedding is not a usable vector")
    return array("f", (x / norm for x in vector))


class EmbeddingIndex:
    """Cosine similarity over cached vectors. Only new notes are embedded."""

    def __init__(self, embedder: Embedder, cache_path: str | Path = ":memory:"):
        self._embedder = embedder
        self._db = sqlite3.connect(str(cache_path))
        self._db.execute("CREATE TABLE IF NOT EXISTS vectors "
                         "(model TEXT, digest TEXT, vector BLOB, PRIMARY KEY (model, digest))")
        self._waiting: dict[str, str] = {}
        self._vectors: dict[str, array] = {}

    def close(self) -> None:
        self._db.close()

    def add(self, key: str, text: str) -> None:
        self._waiting[key] = text

    def _load(self) -> None:
        name = self._embedder.name
        missing = []
        for key, text in self._waiting.items():
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            row = self._db.execute("SELECT vector FROM vectors WHERE model=? AND digest=?",
                                   (name, digest)).fetchone()
            if row:
                self._vectors[key] = array("f", row[0])
            else:
                missing.append((key, digest, text))
        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start:start + EMBED_BATCH]
            vectors = [_unit(v) for v in self._embedder.documents([text for _, _, text in batch])]
            with self._db:
                self._db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", [
                    (name, digest, vector.tobytes()) for (_, digest, _), vector in zip(batch, vectors)])
            self._vectors.update((key, vector) for (key, _, _), vector in zip(batch, vectors))
        self._waiting.clear()

    def rank(self, query: str) -> list[str]:
        self._load()
        if not self._vectors:
            return []
        target = _unit(self._embedder.query(query))
        scores = {key: sum(map(float.__mul__, target, vector)) for key, vector in self._vectors.items()}
        return sorted(scores, key=lambda key: (-scores[key], key))


def _grams(text: str) -> list[str]:
    value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).lower()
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

    def close(self) -> None:
        pass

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


class HybridIndex:
    """Reciprocal rank fusion of several indexes."""

    def __init__(self, *indexes: Any):
        self._indexes = indexes

    def add(self, key: str, text: str) -> None:
        for index in self._indexes:
            index.add(key, text)

    def close(self) -> None:
        for index in self._indexes:
            index.close()

    def rank(self, query: str) -> list[str]:
        scores: Counter[str] = Counter()
        for index in self._indexes:
            for place, key in enumerate(index.rank(query)):
                scores[key] += 1 / (60 + place)
        return sorted(scores, key=lambda key: (-scores[key], key))


# --- memory ----------------------------------------------------------------

class LongTermMemory:
    """Dated notes in the Core journal, plus an index over them.

    Each note is an EVIDENCE node `record/<date>/<digest>` holding
    {"date": "YYYY-MM-DD", "text": ...}. `changes` holds what the notes say has
    changed and where they disagree.
    """

    def __init__(self, core: SemanticCoreBridge, index: Any = None):
        self._core = core
        self._index = BigramIndex() if index is None else index
        self.records: dict[str, dict[str, str]] = {}
        self.changes = ChangeLog()
        for item in ContextRetriever(core).search_all("*", kinds=["EVIDENCE"])["items"]:
            if item["id"].startswith("record/"):
                self._remember(item["id"], json.loads(item["content"]))

    def _remember(self, key: str, record: dict[str, str]) -> None:
        self.records[key] = record
        self._index.add(key, record["text"])
        self.changes.add(key, record["date"], record["text"])

    def add_records(self, records: list[dict[str, str]]) -> int:
        """Store {"date", "text"} notes; repeats are ignored. Returns how many were new."""
        fresh: dict[str, dict[str, str]] = {}
        for record in records:
            text = unicodedata.normalize("NFC", record["text"]).strip()
            if not text:
                raise ValueError("MEMORY_TEXT_EMPTY")
            value = {"date": date.fromisoformat(record["date"]).isoformat(), "text": text}
            digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]
            key = f"record/{value['date']}/{digest}"
            if key not in self.records:
                fresh[key] = value
        items = list(fresh.items())
        for start in range(0, len(items), COMMIT_NOTES):
            batch = items[start:start + COMMIT_NOTES]
            name = "records/" + hashlib.sha256("".join(sorted(k for k, _ in batch)).encode()).hexdigest()[:24]
            self._core.apply_semantic_delta({
                "delta_id": "delta/" + name, "idempotency_key": "idem/" + name,
                "expected_state_version": self._core.state_version, "relations": [],
                "nodes": [{"id": key, "kind": "EVIDENCE", "content": json.dumps(value, ensure_ascii=False)}
                          for key, value in batch]})
            for key, value in batch:
                self._remember(key, value)
        if fresh:
            save_changes(self._core, self.changes)
        return len(fresh)

    def search(self, query: str, limit: int = 3) -> list[dict[str, str]]:
        """The most related notes, best first."""
        if not query.strip():
            raise ValueError("MEMORY_QUERY_EMPTY")
        return [{"id": key, **self.records[key]} for key in self._index.rank(query)[:limit]]

    def with_changes(self, notes: list[dict[str, str]]) -> list[dict[str, str]]:
        """The same notes, marked where a value is out of date or disputed.

        The note that holds the newer or disagreeing value is added when the
        search did not find it, so an old value never reaches the model alone.
        """
        result, listed = [], {note["id"] for note in notes}
        for note in notes:
            remarks = []
            for change in self.changes.about(note["id"]):
                other = change.new if change.old.record == note["id"] else change.old
                mine = change.old if other is change.new else change.new
                if change.kind == CONFLICT:
                    remarks.append(f"「{mine.value}」は{other.day}のメモの「{other.value}」と食い違い、どちらが正しいか未確認")
                elif other.kind == "cancel":
                    remarks.append(f"{other.day}に{other.value}になった")
                else:
                    remarks.append(f"「{mine.value}」は古い情報。{other.day}に「{other.value}」へ変わった")
                if other.record not in listed:
                    listed.add(other.record)
                    notes = [*notes, {"id": other.record, **self.records[other.record]}]
            if self.changes.is_proposal(note["id"]):
                remarks.append("決定ではない")
            result.append({**note, "text": note["text"] + (f"（注: {'。'.join(remarks)}）" if remarks else "")})
        found = {note["id"] for note in result}
        return result + (self.with_changes([n for n in notes if n["id"] not in found]) if len(notes) > len(result) else [])


def answer(question: str, notes: list[dict[str, str]],
           base_url: str = "http://127.0.0.1:8080") -> dict[str, Any]:
    """Ask the local chat model, giving it only these notes."""
    if not notes:
        return {"found": False, "answer": ""}
    lines = [f"- [{note['date']}] {note['text']}" for note in sorted(notes, key=lambda n: n["date"])]
    reply = _call(base_url.rstrip("/") + "/v1/chat/completions", {
        "messages": [{"role": "system", "content": ANSWER_SYSTEM},
                     {"role": "user", "content": "メモ:\n" + "\n".join(lines) + f"\n\n質問: {question}"}],
        "temperature": 0, "max_tokens": 200, "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "answer", "strict": True, "schema": ANSWER_SCHEMA}}})
    try:
        value = json.loads(reply["choices"][0]["message"]["content"])
    except json.JSONDecodeError as exc:
        raise LocalServerError("the model reply was cut off") from exc
    return value if value["found"] else {"found": False, "answer": ""}
