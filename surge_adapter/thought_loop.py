"""Answer a question over records that do not fit in a small LLM's context.

The code owns the loop. The model makes only narrow choices, each in one short
call: what kind of question it is, whether it has to be split, and
what one record says about it. SURGE holds everything in between, and picking the latest value,
counting and adding up are done by the Core and by code, not by the model.
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from surge_adapter.thought_memory import (
    COUNT, FIRST, LATEST, LIST, PICKS, SUM, ThoughtMemory, normalize)

NONE = "なし"
NOT_FOUND = {"found": False, "answer": "記録にありません"}

# Examples are about a school on purpose: they show the format, not business vocabulary.
ANSWER_SYSTEM = """業務メモをもとに質問に答えます。渡された情報だけを根拠にします。
日付の新しい情報が古い情報を上書きします。案だけで決まらなかったことは答えにしません。
[ ] の中はメモを書いた日です。answer には答えだけを短く書き、情報の中に答えがなければ「なし」と書きます。

例
情報:
- [2025-04-02] 合唱部の部長は青木さん。発表会は9月3日に決まった。
- [2025-06-01] 合唱部の部長が上野さんに代わった。
質問: 合唱部の今の部長は誰ですか?
{"answer":"上野さん"}
質問: 合唱部の発表会はいつですか?
{"answer":"9月3日"}
質問: 合唱部の部費はいくらですか?
{"answer":"なし"}"""
ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer"],
    "properties": {"answer": {"type": "string", "maxLength": 200}}}

KIND_SYSTEM = """質問の種類を見分けます。
about: 質問に出てくる人名や件名を、そのまま書き写す。
pick: 最新=今の値や決まっている値 最初=変更される前の値 件数=何件・何回あったか 合計=全部足した金額や量 一覧=経緯や一覧

質問: 会報の締め切りはいつですか?
{"about":"会報","pick":"最新"}
質問: 体育館の雨漏りは今までに何回ありましたか?
{"about":"体育館","pick":"件数"}
質問: 体育祭の予算は今いくらですか?
{"about":"体育祭","pick":"最新"}
質問: 花壇の当番は、もともと誰でしたか?
{"about":"花壇","pick":"最初"}
質問: 石田さんの本の購入費は全部でいくらですか?
{"about":"石田さん","pick":"合計"}
質問: 合唱部の今の部長の誕生日はいつですか?
{"about":"合唱部","pick":"最新"}
質問: 音楽室の修理で壊れた窓は何枚でしたか?
{"about":"音楽室","pick":"件数"}
質問: 文化祭の会場はどう変わってきましたか?
{"about":"文化祭","pick":"一覧"}
質問: 青木さんの住所はどこですか?
{"about":"青木さん","pick":"最新"}"""
KIND_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["about", "pick"],
    "properties": {"about": {"type": "string", "maxLength": 40}, "pick": {"enum": list(PICKS)}}}

SPLIT_SYSTEM = """質問が「誰か」や「何か」を経由しているかを見分けます。
「合唱部の部長の誕生日」のように、間にいる人や物が分からないと答えを調べられない質問だけを2つに分けます。
first: 先に調べる質問。分けなくてよければ「なし」。
then: 次に調べる質問。first の答えが入るところは ＜1＞ と書く。分けなくてよければ「なし」。

質問: 会報の締め切りはいつですか?
{"first":"なし","then":"なし"}
質問: 合唱部の今の部長の誕生日はいつですか?
{"first":"合唱部の今の部長は誰ですか?","then":"＜1＞の誕生日はいつですか?"}
質問: 体育祭の予算は今いくらですか?
{"first":"なし","then":"なし"}
質問: 図書室の本はどの店から買いましたか?
{"first":"なし","then":"なし"}
質問: 園芸部をいままとめている部長は、どのクラスの人ですか?
{"first":"園芸部のいまの部長は誰ですか?","then":"＜1＞はどのクラスの人ですか?"}
質問: 花壇の当番は、もともと誰でしたか?
{"first":"なし","then":"なし"}
質問: 青木さんの住所はどこですか?
{"first":"なし","then":"なし"}"""
SPLIT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["first", "then"],
    "properties": {"first": {"type": "string", "maxLength": 60}, "then": {"type": "string", "maxLength": 60}}}

READ_SYSTEM = """メモ1件に、質問の答えになる言葉が書かれているかを調べます。
書かれていれば、その言葉だけをメモのまま短く書き写します。書かれていなければ「なし」と書きます。
別の人や別の件の話、案だけで決まらなかった話は「なし」です。

質問: 合唱部の今の部長は誰ですか?
メモ: 合唱部の部長が上野さんに代わった。
{"answer":"上野さん"}
質問: 合唱部の今の部長は誰ですか?
メモ: 合唱部の楽譜を石田さんが整理した。
{"answer":"なし"}
質問: 発表会はいつですか?
メモ: 発表会は9月3日ではなく9月10日になった。
{"answer":"9月10日"}
質問: 発表会はいつですか?
メモ: 発表会を10月1日にする話が出たが、やめることになった。
{"answer":"なし"}
質問: 石田さんの本の購入費は全部でいくらですか?
メモ: 石田さんが本を購入。代金は2,400円。
{"answer":"2,400円"}
質問: 図書室の本はどの店から買いましたか?
メモ: 図書室の本が南町書店から届いた。係は青木さん。
{"answer":"南町書店"}"""

COUNT_SYSTEM = """質問で数えたい出来事が、メモ1件に書かれているかを「はい」「いいえ」で答えます。

質問: 体育館の雨漏りは今までに何回ありましたか?
メモ: 体育館で雨漏り。バケツを置いて対応した。
{"answer":"はい"}
質問: 体育館の雨漏りは今までに何回ありましたか?
メモ: 体育館の床を青木さんが掃除した。
{"answer":"いいえ"}
質問: 図書室の本の紛失は何件ですか?
メモ: 図書室の本の並べ方を見直すことになった。
{"answer":"いいえ"}
質問: 図書室の本の紛失は何件ですか?
メモ: 図書室で本がなくなっていると連絡。石田さんが見つけて棚に戻した。
{"answer":"はい"}"""
READ_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer"],
    "properties": {"answer": {"type": "string", "maxLength": 40}}}
COUNT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer"],
    "properties": {"answer": {"enum": ["はい", "いいえ"]}}}


class ChatModel(Protocol):
    def complete(self, system: str, user: str, schema: dict[str, Any], max_tokens: int) -> dict[str, Any]: ...


@dataclass
class LocalChatModel:
    """Schema-constrained calls to a local OpenAI-compatible server (llama-server)."""
    base_url: str = "http://127.0.0.1:8080"
    timeout: float = 600.0
    template_kwargs: dict[str, Any] = field(default_factory=lambda: {"enable_thinking": False})
    calls: list[dict[str, Any]] = field(default_factory=list)

    def complete(self, system: str, user: str, schema: dict[str, Any], max_tokens: int) -> dict[str, Any]:
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0, "max_tokens": max_tokens, "cache_prompt": True,
            "chat_template_kwargs": self.template_kwargs,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "reply", "strict": True, "schema": schema}}}
        request = urllib.request.Request(
            self.base_url.rstrip("/") + "/v1/chat/completions",
            json.dumps(body, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            reply = json.loads(response.read())
        choice = reply["choices"][0]
        self.calls.append({"reply": choice["message"]["content"], **reply.get("timings", {})})
        try:
            return json.loads(choice["message"]["content"])
        except json.JSONDecodeError as exc:  # cut off by max_tokens
            raise ValueError("MODEL_REPLY_TRUNCATED") from exc


def total(values: list[str]) -> str | None:
    """Sum amounts such as 12,000円 or 3万円; None unless each value holds one amount in one unit."""
    amounts, units = [], set()
    for value in values:
        found = re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(万|千)?(円|個|件|回|人|時間|分|本|枚|冊|台|日|月|年|[A-Za-z%]+)?",
                           unicodedata.normalize("NFKC", value))
        if len(found) != 1:
            return None
        number, scale, unit = found[0]
        amounts.append(float(number.replace(",", "")) * {"万": 10000, "千": 1000, "": 1}[scale])
        units.add(unit)
    units.discard("")
    if not amounts or len(units) > 1:
        return None
    return f"{sum(amounts):.10g}" + "".join(units)


def resolve(pick: str, findings: list[dict[str, Any]]) -> str | None:
    """The answer of one step, or None when the findings do not settle it."""
    if not findings:
        return None
    if pick == LATEST:
        return next(f["value"] for f in findings if f["current"])
    if pick == FIRST:
        return findings[0]["value"]
    if pick == COUNT:
        return f"{len(findings)}件"
    if pick == SUM:
        return total([f["value"] for f in findings])
    return "、".join(f["value"] for f in findings)


def as_answer(reply: dict[str, Any]) -> dict[str, Any]:
    value = reply["answer"].strip()
    return dict(NOT_FOUND) if value in ("", NONE) else {"found": True, "answer": value}


@dataclass
class ThoughtLoop:
    model: ChatModel
    memory: ThoughtMemory
    max_records: int = 12  # read for one value
    max_listed: int = 40  # read for counting, adding, listing ...
    patience: int = 8  # ... unless this many in a row add nothing

    def run(self, question: str) -> dict[str, Any]:
        run = self.memory.run_id(question)
        finished = self.memory.answer(run)
        if finished is not None:
            return {**finished, "run": run, "reused": True}
        plan = self.memory.plan(run)
        if plan is None:
            plan = self._plan(question)
            self.memory.add_plan(run, question, plan)
        steps, value = self.memory.steps(run), ""
        for number, planned in enumerate(plan):
            if number < len(steps):
                step = steps[number]
            else:
                step = self.memory.add_step(
                    run, number, planned["ask"].replace("＜1＞", value), planned["about"] or value, planned["pick"])
            if not step["read"]:  # new, or left open by a crash
                self.memory.add_findings(step, self._read(step))
            value = resolve(step["pick"], self.memory.findings(step["id"]))
            if value is None:
                break
        answer = self._answer(question, self.memory.steps(run), value)
        self.memory.add_answer(run, answer)
        return {**answer, "run": run, "reused": False}

    def _plan(self, question: str) -> list[dict[str, str]]:
        """One step, or two when the question goes through somebody or something unnamed.
        A second step has no `about`: it is about whatever the first step finds."""
        kind = self.model.complete(KIND_SYSTEM, f"質問: {question}", KIND_SCHEMA, 80)
        last = {"ask": question, "about": kind["about"], "pick": kind["pick"]}
        if kind["pick"] not in (LATEST, FIRST):
            return [last]
        split = self.model.complete(SPLIT_SYSTEM, f"質問: {question}", SPLIT_SCHEMA, 120)
        then = re.sub(r"[＜<]1[＞>]", "＜1＞", split["then"])
        if split["first"].strip() in ("", NONE) or "＜1＞" not in then:
            return [last]
        return [{**last, "ask": split["first"], "pick": LATEST}, {**last, "ask": then, "about": ""}]

    def _read(self, step: dict[str, Any]) -> list[dict[str, str]]:
        """Read the best-ranked records one at a time; small models mix up records read together."""
        ranked = self.memory.search(step["ask"])
        named = [k for k in ranked if normalize(step["about"]) in normalize(self.memory.records[k]["text"])]
        ranked = named or ranked  # records that name the subject, if any do
        single, counting = step["pick"] in (LATEST, FIRST), step["pick"] == COUNT
        findings, misses = [], 0
        for key in ranked[:self.max_records if single else self.max_listed]:
            text = self.memory.records[key]["text"]
            value = self.model.complete(
                COUNT_SYSTEM if counting else READ_SYSTEM, f"質問: {step['ask']}\nメモ: {text}",
                COUNT_SCHEMA if counting else READ_SCHEMA, 60)["answer"].strip()
            if counting:
                value = text[:40] if value == "はい" else NONE
            # A value that is not in the record was invented.
            if value and value != NONE and normalize(value) in normalize(text):
                findings.append({"record": key, "value": value})
                misses = 0
            else:
                misses += 1
                if not single and misses >= self.patience:
                    break
        return findings

    def _answer(self, question: str, steps: list[dict[str, Any]], value: str | None) -> dict[str, Any]:
        """Return the settled value as is; only open-ended lists need the model to word them."""
        if not self.memory.findings(steps[-1]["id"]):
            return dict(NOT_FOUND)
        if value is not None and steps[-1]["pick"] != LIST:
            return {"found": True, "answer": value}
        return self._word(question, steps)

    def _word(self, question: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        notes = "\n".join("\n".join([f"■ {step['ask']}"] + [
            f"- [{f['date']}] {f['value']}" for f in self.memory.findings(step["id"])]) for step in steps)
        return as_answer(self.model.complete(
            ANSWER_SYSTEM, f"情報:\n{notes}\n質問: {question}", ANSWER_SCHEMA, 200))
