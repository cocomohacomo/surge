"""Answer a question over records that do not fit in a small LLM's context.

The code owns the loop. The model makes only narrow choices, each in one short
call: how to split the question, and what each of a handful of records says
about one part. SURGE holds everything in between, and picking the latest value,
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

NOT_FOUND = {"found": False, "answer": "記録にありません"}
NONE = "なし"

ANSWER_SYSTEM = (
    "あなたは業務メモをもとに質問に答える係です。渡された情報だけを根拠にします。"
    "日付の新しい情報が古い情報を上書きします。検討中や見送りになった案は決定ではありません。"
    "答えが情報の中にあれば found を true にし、answer に答えだけを短く書きます。"
    "答えが情報の中になければ found を false にします。")
ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["found", "answer"],
    "properties": {"found": {"type": "boolean"}, "answer": {"type": "string", "maxLength": 200}}}

# The examples are about a school on purpose: they show the format, not business vocabulary.
PLAN_SYSTEM = """質問に答えるために、記録から調べることを順番に並べます。
ask は調べること、pick は見つかった値の使い方です。
最新=今の値 最初=変更される前の最初の値 件数=何件・何回あったか 合計=金額などを足す 一覧=その他
別のことが分からないと調べられない場合だけ2つに分け、1つ目の答えを ＜1＞ と書きます。

質問: 会報の締め切りはいつですか?
{"steps":[{"ask":"会報の締め切りはいつか","pick":"最新"}]}
質問: 花壇の当番は、もともと誰でしたか?
{"steps":[{"ask":"花壇の当番は誰か","pick":"最初"}]}
質問: 体育館の雨漏りは今までに何回ありましたか?
{"steps":[{"ask":"体育館の雨漏り","pick":"件数"}]}
質問: 図書係の本の購入費は全部でいくらですか?
{"steps":[{"ask":"図書係の本の購入費はいくらか","pick":"合計"}]}
質問: 合唱部の今の部長の誕生日はいつですか?
{"steps":[{"ask":"合唱部の部長は誰か","pick":"最新"},{"ask":"＜1＞の誕生日はいつか","pick":"最新"}]}
質問: 園芸部の部長はどのクラスですか?
{"steps":[{"ask":"園芸部の部長は誰か","pick":"最新"},{"ask":"＜1＞のクラスはどこか","pick":"最新"}]}
質問: 青木さんの住所はどこですか?
{"steps":[{"ask":"青木さんの住所はどこか","pick":"最新"}]}"""
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["steps"],
    "properties": {"steps": {"type": "array", "minItems": 1, "maxItems": 3, "items": {
        "type": "object", "additionalProperties": False, "required": ["ask", "pick"],
        "properties": {"ask": {"type": "string", "maxLength": 60}, "pick": {"enum": list(PICKS)}}}}}}

READ_SYSTEM = """メモを1件ずつ確認し、「調べること」の答えがそのメモに書かれているかを判定します。
書かれていれば、答えの部分だけをメモの言葉のまま短く書き写します。
書かれていない、別の人や別の件の話である、案だけで決まらなかった、のどれかなら「なし」と書きます。

例
1. [2025-04-02] 合唱部の部長は青木さんになった。
2. [2025-05-10] 園芸部の部長は石田さん。
3. [2025-06-01] 合唱部の部長が上野さんに代わった。
4. [2025-06-20] 合唱部の部長を江口さんにする話が出たが、やめることになった。
調べること: 合唱部の部長は誰か
{"1":"青木さん","2":"なし","3":"上野さん","4":"なし"}"""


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


@dataclass
class ThoughtLoop:
    model: ChatModel
    memory: ThoughtMemory
    batch_records: int = 10
    max_batches: int = 4

    def run(self, question: str) -> dict[str, Any]:
        run = self.memory.run_id(question)
        finished = self.memory.answer(run)
        if finished is not None:
            return {**finished, "run": run, "reused": True}
        plan = self.memory.plan(run)
        if plan is None:
            plan = self.model.complete(PLAN_SYSTEM, f"質問: {question}", PLAN_SCHEMA, 300)["steps"]
            self.memory.add_plan(run, question, plan)
        steps, values = self.memory.steps(run), []
        for number, planned in enumerate(plan):
            if number < len(steps):
                step = steps[number]
            else:
                ask = re.sub(r"[＜<](\d)[＞>]", lambda m: (values + [m[0]] * 9)[int(m[1]) - 1], planned["ask"])
                step = self.memory.add_step(run, number, ask, planned["pick"])
            if not step["read"]:  # new, or left open by a crash
                self.memory.add_findings(step, self._read(step))
            value = resolve(step["pick"], self.memory.findings(step["id"]))
            if value is None:
                break
            values.append(value)
        answer = self._answer(question, self.memory.steps(run), values if len(values) == len(plan) else [])
        self.memory.add_answer(run, answer)
        return {**answer, "run": run, "reused": False}

    def _read(self, step: dict[str, Any]) -> list[dict[str, str]]:
        """Read ranked records in batches. One value: stop at the first batch that has it.
        Counting, adding, listing: stop at the first batch that adds nothing."""
        ranked, findings = self.memory.search(step["ask"]), []
        single = step["pick"] in (LATEST, FIRST)
        for start in range(0, self.batch_records * self.max_batches, self.batch_records):
            keys = sorted(ranked[start:start + self.batch_records])
            found = self._extract(step["ask"], keys) if keys else []
            findings += found
            if bool(found) == single or not keys or (single and start):
                break
        return findings

    def _extract(self, ask: str, keys: list[str]) -> list[dict[str, str]]:
        records = [self.memory.records[key] for key in keys]
        numbers = [str(n) for n in range(1, len(keys) + 1)]
        schema = {"type": "object", "additionalProperties": False, "required": numbers,
                  "properties": {n: {"type": "string", "maxLength": 40} for n in numbers}}
        reply = self.model.complete(
            READ_SYSTEM, "\n".join(f"{n}. [{r['date']}] {r['text']}" for n, r in zip(numbers, records))
            + f"\n調べること: {ask}", schema, 500)
        findings = []
        for number, key, record in zip(numbers, keys, records):
            value = reply[number].strip()
            # A value that is not in the record was invented or misattributed.
            if value and value != NONE and normalize(value) in normalize(record["text"]):
                findings.append({"record": key, "value": value})
        return findings

    def _answer(self, question: str, steps: list[dict[str, Any]], values: list[str]) -> dict[str, Any]:
        """Return the settled value as is; only open-ended lists need the model to word them."""
        findings = self.memory.findings(steps[-1]["id"])
        if not findings:
            return dict(NOT_FOUND)
        if values and steps[-1]["pick"] != LIST:
            return {"found": True, "answer": values[-1]}
        return self.model.complete(
            ANSWER_SYSTEM, f"情報:\n{self.notes(steps)}\n\n質問: {question}", ANSWER_SCHEMA, 200)

    def notes(self, steps: list[dict[str, Any]]) -> str:
        return "\n".join("\n".join([f"■ {step['ask']}"] + [
            f"- [{f['date']}] {f['value']}" for f in self.memory.findings(step["id"])]) for step in steps)
