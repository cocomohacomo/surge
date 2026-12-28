"""A thought loop that works out likely questions before they are asked.

What people ask about one project or person they tend to ask about the next.
Every question asked becomes an interest, and idle time is spent asking it of
the other subjects in the records, one short model call at a time, exactly as
if somebody had asked. When a record arrives, the answers it bears on are worked
out again. A question that was prepared is answered at once, any other one is
thought through on the spot.

Nothing is prepared before the first question. Letting a 2B model note down
facts of its own choosing was tried and made answers worse.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from surge_adapter.thought_loop import NONE, REPHRASE, Prompt, ThoughtLoop
from surge_adapter.thought_memory import normalize

MAX_INTERESTS = 12  # the latest ones are pursued
QUOTED = re.compile("「([^「」]{1,40})」")
PERSON = re.compile("(?<![おご])(?!皆)[一-龠々ァ-ヶーA-Za-z]{1,12}(?:さん|様|氏)")


@dataclass(frozen=True)
class Thought:
    """One question to work out ahead of time."""
    about: str
    question: str
    plan: str  # JSON


@dataclass
class PreparedLoop(ThoughtLoop):
    focus: list[str] = field(default_factory=list)  # records whose subjects are thought about first

    def __post_init__(self) -> None:
        self._texts: dict[str, str] = {}  # record -> normalized text
        self._states: dict[str, str] = {}
        self._subjects: dict[str, None] = {}  # names of projects and people, in order of appearance
        self._half_done: dict[tuple[str, str], dict[str, Any]] = {}
        self._ready: dict[tuple[str, str], dict[str, Any]] = {}  # (subject, kind of question) -> answer
        self._asked: dict[str, tuple[str, str]] = {}  # question as it was worded -> the same
        self._see_records()
        self._interests = sorted(self.memory.kept("interest/"), key=lambda i: i["since"])
        for ready in self.memory.kept("ready/"):
            if self._holds(ready):
                self._ready[ready["about"], ready["kind"]] = ready
                self._asked[normalize(ready["question"])] = ready["about"], ready["kind"]

    # --- answering -----------------------------------------------------------

    def run(self, question: str) -> dict[str, Any]:
        self._see_records()
        run = self.memory.run_id(question)
        known = self._asked.get(normalize(question))
        plan = None
        if known is None:
            plan = self.memory.plan(run)
            if plan is None:
                plan = self._plan(question)
                self.memory.add_plan(run, question, plan)
            known = _subject(plan[0]["about"]), _kind(plan)
            self._take_interest(question, known, plan)
        ready = self._ready.get(known)
        if ready is not None and self._holds(ready):
            return {**ready["answer"], "run": ready["run"], "reused": True}
        if plan is None:  # asked before, but the records on it have changed since
            plan = self.memory.plan(run) or self._plan(question)
            if self.memory.plan(run) is None:
                self.memory.add_plan(run, question, plan)
        answer = self._work_out(run, question, plan)
        self._keep(run, question, known, answer)
        return {**answer, "run": run, "reused": False}

    # --- thinking ahead ------------------------------------------------------

    def next_thought(self) -> Thought | None:
        """The most useful question to work out now, or None when all are answered."""
        self._see_records()
        near = "".join(self._texts[k] for k in self.focus if k in self._texts)
        subjects = sorted(self._subjects, key=lambda s: normalize(s) not in near)  # keeps the order otherwise
        for interest in reversed(self._interests[-MAX_INTERESTS:]):
            for subject in subjects:
                if _is_person(subject) != _is_person(interest["name"]):
                    continue
                ready = self._ready.get((_subject(subject), interest["kind"]))
                if ready is None or not self._holds(ready):
                    return Thought(subject, interest["question"].replace(interest["name"], subject), json.dumps(
                        [{key: value.replace(interest["name"], subject) if key in ("ask", "about") else value
                          for key, value in step.items()} for step in interest["plan"]], ensure_ascii=False))
        return None

    def think(self, thought: Thought) -> None:
        """Work out one question. An interrupted thought goes on where it stopped."""
        plan = json.loads(thought.plan)
        known = _subject(thought.about), _kind(plan)
        run = "ahead/" + _digest([*known, *sorted(self.memory.records)])
        if self.memory.plan(run) is None:
            self.memory.add_plan(run, thought.question, plan)
        model = self.model
        self.model = _Resumable(model, self._half_done)
        try:
            answer = self._work_out(run, thought.question, plan)
        finally:
            self.model = model
        self._half_done.clear()
        self._keep(run, thought.question, known, answer)

    # --- bookkeeping ---------------------------------------------------------

    def _see_records(self) -> None:
        fresh = sorted(self.memory.records.keys() - self._texts.keys())
        if not fresh:
            return
        self._states.clear()
        for key in fresh:
            text = self.memory.records[key]["text"]
            self._texts[key] = normalize(text)
            self._subjects.update(dict.fromkeys(QUOTED.findall(text) + PERSON.findall(text)))
        for name in list(self._subjects):  # "担当田中さん" next to "田中さん"
            if _is_person(name) and any(name != other and name.endswith(other) for other in self._subjects):
                del self._subjects[name]

    def _take_interest(self, question: str, known: tuple[str, str], plan: list[dict[str, Any]]) -> None:
        name = next((s for s in self._subjects if _subject(s) == known[0]), None)
        if name is None or name not in question:
            return  # not about a subject that can be exchanged for another
        old = next((i for i in self._interests if i["kind"] == known[1]), None)
        if old is not None:
            self._interests.remove(old)  # its turn comes first again
            self._interests.append(old)
            return
        interest = {"kind": known[1], "name": name, "question": question, "plan": plan,
                    "since": len(self._interests)}
        self.memory.keep("interest/" + _digest([known[1]]), interest)
        self._interests.append(interest)

    def _keep(self, run: str, question: str, known: tuple[str, str], answer: dict[str, Any]) -> None:
        subjects = {known[0], *(_subject(step["about"]) for step in self.memory.steps(run))}
        ready = {"about": known[0], "kind": known[1], "question": question, "answer": answer, "run": run,
                 "depends": {subject: self._state(subject) for subject in subjects}}
        self.memory.keep("ready/" + _digest(ready), ready)
        self._ready[known] = ready
        self._asked[normalize(question)] = known

    def _holds(self, ready: dict[str, Any]) -> bool:
        """An answer holds until a record arrives that names one of the subjects it went through."""
        return all(self._state(subject) == state for subject, state in ready["depends"].items())

    def _state(self, subject: str) -> str:
        """Names the records that bear on a subject: those that name it, or all if none does."""
        if subject not in self._states:
            naming = [key for key, text in self._texts.items() if subject in text]
            self._states[subject] = _digest(sorted(naming or self._texts))
        return self._states[subject]


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]


def _subject(name: str) -> str:
    return normalize(name).strip("「」")


def _is_person(name: str) -> bool:
    return PERSON.fullmatch(name) is not None


def _kind(plan: list[dict[str, Any]]) -> str:
    """Questions of one kind differ only in whom or what they are about."""
    return json.dumps([[step["wanted"], step["pick"], step["form"], step["follows"]] for step in plan],
                      ensure_ascii=False)


class _Resumable:
    """Keeps the replies of an unfinished thought, so an interruption costs one call, not all of them."""

    def __init__(self, model: Any, replies: dict[tuple[str, str], dict[str, Any]]):
        self._model, self._replies = model, replies

    def complete(self, prompt: Prompt, user: str) -> dict[str, Any]:
        key = prompt.rule, user
        if key not in self._replies:
            try:
                self._replies[key] = self._model.complete(prompt, user)
            except ValueError:  # cut off; trying again would end the same way
                self._replies[key] = {"words": []} if prompt is REPHRASE else {"answer": NONE}
        return self._replies[key]
