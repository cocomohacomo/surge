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
import time
import unicodedata
import urllib.error
import urllib.request
from array import array
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from surge_adapter.context_retrieval import ContextRetriever
from surge_adapter.memory_changes import CONFLICT, Change, ChangeLog, save_changes
from surge_adapter.packet_ingest import PacketRejected
from surge_adapter.semantic_core_bridge import SemanticCoreBridge

COMMIT_NOTES = 500  # the Core limits how many nodes one transaction may hold
EMBED_BATCH = 32

# The model first says what is being asked and picks the note, and only then
# answers. Deciding "found" first made a 2B model reject notes that had the answer.
ANSWER_SYSTEM = (
    "あなたは利用者のメモをもとに質問に答える係です。渡されたメモだけを根拠にします。"
    "番号が大きいほど新しいメモです。内容が食い違うときは、番号の大きいメモを選びます。"
    "最初に asked に、質問が何を聞いているかを短く書きます（例: 会議の開始時刻、担当者の名前）。"
    "次に note に、質問の答えが書かれているメモの番号を入れます。"
    "言葉が違っても、「車の修理代」と「自動車の整備費」のように意味が同じなら答えとみなします。"
    "話題が近くても、聞かれていること（日付、金額、名前など）そのものが書かれていなければ、note を 0 にします。"
    "次に answer に、そのメモから答えだけを短く書きます。note が 0 なら answer は空にします。")
# Worked examples steer a small model better than more instructions do.
ANSWER_EXAMPLES = (
    (("車の修理代は8万円だった。", "車検は来年の3月。", "駐車場を探している。"),
     "自動車の整備にいくらかかった？", {"asked": "整備の費用", "note": 1, "answer": "8万円"}),
    (("町内会の会長が新しく決まった。", "町内会費は年3000円。", "公民館の鍵を借りた。"),
     "町内会の会長の名前は？", {"asked": "会長の名前", "note": 0, "answer": ""}),
    (("ピアノの先生が変わった。", "調律は年に一度頼む。", "楽譜は図書室で借りられる。"),
     "伴奏の本はどこで手に入る？", {"asked": "楽譜がある場所", "note": 3, "answer": "図書室"}),
    (("犬の餌を変えた。", "犬の散歩は朝にしている。", "動物病院に予約を入れた。"),
     "犬の体重は何キロ？", {"asked": "犬の体重", "note": 0, "answer": ""}),
    (("動物病院は日曜が休み。", "犬の餌を変えた。", "猫を預かることになった。"),
     "ペットの診察は日曜も受けられる？", {"asked": "日曜の診察の有無", "note": 1, "answer": "受けられない（日曜は休み）"}),
    (("歓迎会の店を予約した。", "歓迎会には12人が来る。", "幹事は交代で務める。"),
     "歓迎会の会費はいくら？", {"asked": "歓迎会の会費", "note": 0, "answer": ""}),
)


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


def _word_pairs(text: str) -> set[str]:
    """Pairs of neighbouring characters inside words, without the hiragana that joins them."""
    words = re.findall(r"[一-龥々ァ-ヴーA-Za-z0-9]{2,}", unicodedata.normalize("NFKC", text).lower())
    return {word[n:n + 2] for word in words for n in range(len(word) - 1)}


# --- memory ----------------------------------------------------------------

def open_store(path: str | Path, wait: float = 30.0) -> SemanticCoreBridge:
    """Open the journal, waiting while another process is using it."""
    deadline = time.monotonic() + wait
    while True:
        try:
            return SemanticCoreBridge(path)
        except PacketRejected as exc:
            if "JOURNAL_WRITER_LOCKED" not in str(exc):
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError("ほかの処理がメモを使用中です。少し待ってから、もう一度実行してください。") from exc
        time.sleep(0.05)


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

    def _on_topic(self, notes: list[dict[str, str]], question: str) -> set[str]:
        """The best note, notes whose subject shares a word with the question, and what these replaced or dispute."""
        asked, chosen = _word_pairs(question), {note["id"] for note in notes[:1]}
        for note in notes:
            if any(asked & _word_pairs(fact.subject) for fact in self.changes.facts.get(note["id"], [])):
                chosen.add(note["id"])
        for key in list(chosen):
            chosen |= {fact.record for change in self.changes.about(key) for fact in (change.old, change.new)}
            chosen |= {fact.record for _, earlier in self.changes.earlier(key) for fact in earlier}
        return chosen

    def with_changes(self, notes: list[dict[str, str]], question: str | None = None) -> list[dict[str, str]]:
        """The same notes, marked where a value is out of date or disputed.

        The note that holds the newer or disagreeing value is added when the
        search did not find it. With a question, notes on other topics only get
        a mark on values that no longer hold: anything more draws a small model
        away from the note that answers. `notes` are best first.
        """
        result, waiting, listed = [], list(notes), {note["id"] for note in notes}
        chosen = None if question is None else self._on_topic(notes, question)
        while waiting:
            note, remarks = waiting.pop(0), []
            related = chosen is None or note["id"] in chosen
            for change in self.changes.about(note["id"]):
                mine, other = ((change.old, change.new) if change.old.record == note["id"]
                               else (change.new, change.old))
                if change.kind == CONFLICT and not related:
                    continue
                if change.kind == CONFLICT:
                    remarks.append(f"「{mine.value}」は{other.day}のメモの「{other.value}」と食い違い、どちらが正しいか未確認")
                elif other.kind == "cancel":
                    remarks.append(f"{other.day}に{other.value}になった")
                else:
                    remarks.append(f"「{mine.value}」は古い情報。{other.day}に「{other.value}」へ変わった")
                if related and other.record not in listed:
                    listed.add(other.record)
                    waiting.append({"id": other.record, **self.records[other.record]})
            for fact, earlier in self.changes.earlier(note["id"]) if related else []:
                values = "、".join(f"「{old.value}」（{old.day}）" for old in (earlier if len(earlier) < 5 else earlier[:1] + earlier[-3:]))
                remarks.append(f"「{fact.value}」の前は{values}")
            if self.changes.is_proposal(note["id"]):
                remarks.append("決定ではない")
            result.append({**note, "text": note["text"] + (f"（注: {'。'.join(remarks)}）" if remarks else "")})
        return result

    def disputes(self, notes: list[dict[str, str]], reply: str) -> list[Change]:
        """Open conflicts that a reader of this answer must be told about.

        Small models tend to pick the newest value and stay silent about the
        other one, so the program says it. `notes` are the search results, best
        first. A conflict counts when it concerns the best note, or when the
        answer repeats one of its values.
        """
        text = "".join(unicodedata.normalize("NFKC", reply).split())
        found = []
        for place, note in enumerate(notes):
            for change in self.changes.about(note["id"]):
                values = ("".join(v.split()) for v in (change.old.value, change.new.value))
                if change.kind == CONFLICT and change not in found and (not place or any(v in text for v in values)):
                    found.append(change)
        return found


def _answer_prompt(question: str, texts: Any) -> str:
    # Dates are left out: small models answer "when" with the day a note was written.
    lines = [f"{number}. {text}" for number, text in enumerate(texts, 1)]
    return "メモ:\n" + "\n".join(lines) + f"\n\n質問: {question}"


def _numbers_are_in(answer_text: str, note_text: str) -> bool:
    """False if the answer has a number that the note does not."""
    said, note = (unicodedata.normalize("NFKC", t).replace(",", "") for t in (answer_text, note_text))
    if re.search("[一二三四五六七八九十百千]", note):  # may be the same number written in kanji
        return True
    return set(re.findall(r"\d+", said)) <= set(re.findall(r"\d+", note))


def answer(question: str, notes: list[dict[str, str]],
           base_url: str = "http://127.0.0.1:8080") -> dict[str, Any]:
    """Ask the local chat model, giving it only these notes.

    Returns {"found", "answer", "source"}; source is the note the answer came from.
    """
    missing = {"found": False, "answer": "", "source": None}
    if not notes:
        return missing
    notes = sorted(notes, key=lambda note: note["date"])
    messages = [{"role": "system", "content": ANSWER_SYSTEM}]
    for texts, asked, reply in ANSWER_EXAMPLES:
        messages += [{"role": "user", "content": _answer_prompt(asked, texts)},
                     {"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)}]
    messages.append({"role": "user", "content": _answer_prompt(question, [n["text"] for n in notes])})
    properties = {"asked": {"type": "string", "maxLength": 30},
                  "note": {"enum": list(range(len(notes) + 1))},
                  "answer": {"type": "string", "maxLength": 200}}
    reply = _call(base_url.rstrip("/") + "/v1/chat/completions", {
        "messages": messages,
        "temperature": 0, "max_tokens": 250, "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": {
            "type": "object", "additionalProperties": False,
            "required": list(properties), "properties": properties}}}})
    try:
        value = json.loads(reply["choices"][0]["message"]["content"])
    except json.JSONDecodeError as exc:
        raise LocalServerError("the model reply was cut off") from exc
    text = value["answer"].strip()
    if not value["note"] or not text:
        return missing
    source = notes[value["note"] - 1]
    if not _numbers_are_in(text, source["text"]):
        return missing
    return {"found": True, "answer": text, "source": source}
