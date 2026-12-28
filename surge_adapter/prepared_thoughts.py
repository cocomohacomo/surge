"""What a small LLM can work out about its records before anybody asks.

Idle thinking has two kinds of thought. A record is first noted down as facts
("倉庫", "納期", "8月2日"). Each matter these facts name is then settled: every
record on it is read one by one, as if somebody had asked. A later question
about a settled matter needs only two short calls: what is asked, and which
matter that is. Any other question is thought through from scratch.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from surge_adapter.thought_loop import FORMS, NONE, READ, Prompt, ThoughtLoop, shape
from surge_adapter.thought_memory import FIRST, LATEST, ThoughtMemory, normalize

MAX_ITEMS = 12  # matters of one subject offered to the model at once

NOTE_DOWN = Prompt(
    "メモ1件から、後で聞かれそうな事実を書き出します。\n"
    "about: 誰の、または何の事実か。メモの言葉のまま書く\n"
    "item: 何についての事実か。担当、期限、費用、場所、電話番号のような短い名前\n"
    "form: value の種類。人、会社、場所、日時、金額、番号、ほか\n"
    "value: メモに書かれている値。メモのまま短く書き写す\n"
    "値が変わったときは変わった後の値だけを書きます。やめた案や、値のない話は書きません。事実がなければ facts を空にします。",
    (("メモ: 合唱部の部長が上野さんに代わった。",
      {"facts": [{"about": "合唱部", "item": "部長", "form": "人", "value": "上野さん"}]}),
     ("メモ: 発表会の会場を体育館にする話が出たが、やめることになった。", {"facts": []}),
     ("メモ: 図書室の本が南町書店から届いた。代金は2,400円で、係は青木さん。",
      {"facts": [{"about": "図書室の本", "item": "買った店", "form": "会社", "value": "南町書店"},
                 {"about": "図書室の本", "item": "代金", "form": "金額", "value": "2,400円"},
                 {"about": "図書室の本", "item": "係", "form": "人", "value": "青木さん"}]}),
     ("メモ: 石田さんと花壇を見た。よく咲いていた。", {"facts": []}),
     ("メモ: 発表会は9月3日ではなく9月10日になった。",
      {"facts": [{"about": "発表会", "item": "開催日", "form": "日時", "value": "9月10日"}]})),
    shape(facts={"type": "array", "maxItems": 4, "items": shape(
        about=40, item=20, form={"enum": list(FORMS)}, value=40)}), 260)

WHICH = Prompt(
    "質問が聞いていることを、項目の中から1つ選び、番号で答えます。言い方が違っても意味が同じなら選びます。"
    "同じ意味の項目がなければ 0 と答えます。",
    (("質問: 合唱部をまとめているのは誰ですか?\n項目: 1 練習場所、2 部長、3 部費", {"number": 2}),
     ("質問: 合唱部の発表会はいつですか?\n項目: 1 練習場所、2 部長、3 部費", {"number": 0}),
     ("質問: 図書室の本はいくらでしたか?\n項目: 1 代金、2 買った店", {"number": 1}),
     ("質問: 石田さんの電話番号は?\n項目: 1 学年、2 住所", {"number": 0})),
    shape(number={"enum": list(range(MAX_ITEMS + 1))}), 20)


@dataclass(frozen=True)
class Thought:
    """One piece of idle work: note down a record, or settle a matter."""
    record: str = ""
    about: str = ""
    item: str = ""


@dataclass
class PreparedLoop(ThoughtLoop):
    """A thought loop that can also think ahead, and that uses what it has thought."""
    use: frozenset[str] = frozenset({"first"})  # how questions use the facts: first, gloss, rescue
    settle: bool = True
    max_settling: int = 40  # records read for one matter; idle time allows more than a question does
    facts: dict[str, list[dict[str, str]]] = field(default_factory=dict)  # by record, from the journal
    focus: list[str] = field(default_factory=list)  # records to think about first

    def __post_init__(self) -> None:
        self._naming: dict[str, set[str]] = {}  # subject -> records that name it
        self._items: dict[str, dict[str, str]] = {}  # subject -> matter -> form of its value
        self._texts: dict[str, str] = {}
        self._settled: dict[tuple[str, str], str] = {}
        self._half_read: dict[str, dict[str, Any]] = {}
        for note in self.memory.notes():
            self._absorb(note["record"], note["facts"])
        self._see_records()

    # --- thinking ahead ------------------------------------------------------

    def next_thought(self) -> Thought | None:
        """The most useful thing to work out now, or None when everything is settled."""
        self._see_records()
        order = [k for k in self.focus if k in self.memory.records]
        waiting = [k for k in order if k not in self.facts] or [k for k in self.memory.records if k not in self.facts]
        if waiting:
            return Thought(record=waiting[0])
        if not self.settle:
            return None
        close = set(order)
        subjects = sorted(self._items, key=lambda s: (not close & self._naming[s], -len(self._naming[s]), s))
        return next((Thought(about=s, item=i) for s in subjects for i in list(self._items[s])[:MAX_ITEMS]
                     if self._answered(s, i) is None), None)

    def think(self, thought: Thought) -> None:
        """Do one thought. Its result is journaled at the end; half of a thought is never stored."""
        if thought.record:
            text = self.memory.records[thought.record]["text"]
            try:
                facts = [f for f in self.model.complete(NOTE_DOWN, f"メモ: {text}")["facts"] if self._holds(f, text)]
            except ValueError:  # cut off; trying again would end the same way
                facts = []
            self.memory.add_note(thought.record, facts)
            self._absorb(thought.record, facts)
            return
        ask = f"{self._shown(thought.about)}の今の{thought.item}は何ですか?"
        run = self._run(thought.about, thought.item)
        form = self._items[thought.about][thought.item]
        if self.memory.plan(run) is None:
            self.memory.add_plan(run, ask, [])
        step = next(iter(self.memory.steps(run)), None) or self.memory.add_step(run, 0, ask, thought.about, LATEST)
        if not step["read"]:
            model, limit = self.model, self.max_records
            self.model, self.max_records = _Resumable(model, self._half_read), self.max_settling
            try:
                self.memory.add_findings(step, super()._read(ask, step, form))
            finally:
                self.model, self.max_records = model, limit
            self._half_read.clear()
        self._settled[thought.about, thought.item] = run

    # --- using it ------------------------------------------------------------

    def _read(self, question: str, step: dict[str, Any], form: str) -> list[dict[str, str]]:
        self._see_records()
        findings = self._look_up(step, form) if "first" in self.use else []
        if findings:
            return findings
        model = self.model
        if "gloss" in self.use:
            self.model = _Glossed(model, {r["text"]: self.facts.get(k, []) for k, r in self.memory.records.items()})
        try:
            findings = super()._read(question, step, form)
        finally:
            self.model = model
        if not findings and "rescue" in self.use:
            findings = self._look_up(step, form)
        return findings

    def _look_up(self, step: dict[str, Any], form: str) -> list[dict[str, str]]:
        """Findings from the facts noted down about the subject, if one of its matters is what is asked."""
        about, matters = _subject(step["about"]), {}
        if step["pick"] not in (LATEST, FIRST):
            return []
        for key in sorted(self.facts):
            for fact in self.facts[key]:
                if _subject(fact["about"]) == about and FORMS[form].fullmatch(
                        unicodedata.normalize("NFKC", fact["value"])):
                    matters.setdefault(normalize(fact["item"]), {})[key] = fact["value"]
        items = sorted(matters, key=lambda i: -len(matters[i]))[:MAX_ITEMS]
        if not items:
            return []
        menu = "、".join(f"{n} {item}" for n, item in enumerate(items, 1))
        number = self.model.complete(WHICH, f"質問: {step['ask']}\n項目: {menu}")["number"]
        if not 0 < number <= len(items):
            return []
        return [{"record": k, "value": v} for k, v in matters[items[number - 1]].items()]

    # --- bookkeeping ---------------------------------------------------------

    @staticmethod
    def _holds(fact: dict[str, str], text: str) -> bool:
        """The subject and the value have to be in the record, and differ."""
        about, value = _subject(fact["about"]), normalize(fact["value"])
        return bool(about and value and fact["item"].strip() and about != value
                    and about in normalize(text) and value in normalize(text))

    def _see_records(self) -> None:
        for key in self.memory.records.keys() - self._texts.keys():
            self._texts[key] = normalize(self.memory.records[key]["text"])
            for subject, naming in self._naming.items():
                if subject in self._texts[key]:
                    naming.add(key)

    def _absorb(self, record: str, facts: list[dict[str, str]]) -> None:
        self.facts[record] = facts
        for fact in facts:
            subject = _subject(fact["about"])
            if subject not in self._naming:
                self._naming[subject] = {k for k, text in self._texts.items() if subject in text}
            self._items.setdefault(subject, {}).setdefault(normalize(fact["item"]), fact["form"])

    def _shown(self, subject: str) -> str:
        return subject if subject.endswith(("さん", "様", "氏")) else f"「{subject}」"

    def _run(self, about: str, item: str) -> str:
        """Names the matter and the records it was settled from; a new record on it reopens it."""
        seen = json.dumps([about, item, sorted(self._naming[about])], ensure_ascii=False)
        return "settled/" + hashlib.sha256(seen.encode()).hexdigest()[:24]

    def _answered(self, about: str, item: str) -> str | None:
        run = self._run(about, item)
        if self._settled.get((about, item)) != run:
            steps = self.memory.steps(run)  # settled before a restart?
            if not steps or not steps[0]["read"]:
                return None
            self._settled[about, item] = run
        return run


def _subject(name: str) -> str:
    return normalize(name).strip("「」")


class _Resumable:
    """Keeps the replies of an unfinished thought, so an interruption costs one call, not all of them."""

    def __init__(self, model: Any, replies: dict[str, dict[str, Any]]):
        self._model, self._replies = model, replies

    def complete(self, prompt: Prompt, user: str) -> dict[str, Any]:
        if user not in self._replies:
            try:
                self._replies[user] = self._model.complete(prompt, user)
            except ValueError:  # cut off; trying again would end the same way
                self._replies[user] = {"answer": NONE}
        return self._replies[user]


class _Glossed:
    """Shows the facts noted down from a record below the record."""

    def __init__(self, model: Any, facts: dict[str, list[dict[str, str]]]):
        self._model, self._facts = model, facts

    def complete(self, prompt: Prompt, user: str) -> dict[str, Any]:
        facts = self._facts.get(user.partition("\nメモ: ")[2])
        if prompt is READ and facts:
            user += "（" + "、".join(f"{f['item']}: {f['value']}" for f in facts) + "）"
        return self._model.complete(prompt, user)
