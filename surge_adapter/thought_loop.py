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

PLAN_SYSTEM = """質問に答えるために、記録から何を調べるかを決めます。
first: 答えを調べる前に、先に突き止める必要がある人や物。なければ「なし」。
ask: 調べること。first があるときは、その答えを ＜1＞ と書く。
about: 質問に出てくる人名や件名を、そのまま書き写す。
pick: 見つかった値の使い方。最新=今の値 最初=変更される前の値 件数=何件・何回あったか 合計=全部足した金額や量 一覧=その他

質問: 会報の締め切りはいつですか?
{"first":"なし","ask":"会報の締め切りはいつか","about":"会報","pick":"最新"}
質問: 体育祭の予算は今いくらですか?
{"first":"なし","ask":"体育祭の予算はいくらか","about":"体育祭","pick":"最新"}
質問: 合唱部の今の部長の誕生日はいつですか?
{"first":"合唱部の部長は誰か","ask":"＜1＞の誕生日はいつか","about":"合唱部","pick":"最新"}
質問: 花壇の当番は、もともと誰でしたか?
{"first":"なし","ask":"花壇の当番は誰か","about":"花壇","pick":"最初"}
質問: 体育館の雨漏りは今までに何回ありましたか?
{"first":"なし","ask":"体育館で雨漏りがあった","about":"体育館","pick":"件数"}
質問: 園芸部の部長はどのクラスですか?
{"first":"園芸部の部長は誰か","ask":"＜1＞のクラスはどこか","about":"園芸部","pick":"最新"}
質問: 石田さんの本の購入費は全部でいくらですか?
{"first":"なし","ask":"石田さんの本の購入費はいくらか","about":"石田さん","pick":"合計"}
質問: 青木さんの住所はどこですか?
{"first":"なし","ask":"青木さんの住所はどこか","about":"青木さん","pick":"最新"}"""
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["first", "ask", "about", "pick"],
    "properties": {"first": {"type": "string", "maxLength": 60}, "ask": {"type": "string", "maxLength": 60},
                   "about": {"type": "string", "maxLength": 40}, "pick": {"enum": list(PICKS)}}}

READ_SYSTEM = """メモを1件ずつ確認し、「調べること」の答えがそのメモに書かれているかを判定します。
書かれていれば、答えの部分だけをメモの言葉のまま短く書き写します。
書かれていない、別の人や別の件の話である、案だけで決まらなかった、のどれかなら「なし」と書きます。

例
調べること: 合唱部の部長は誰か
1. [2025-04-02] 合唱部の部長は青木さんになった。
2. [2025-05-10] 合唱部の楽譜を石田さんが整理した。
3. [2025-06-01] 合唱部の部長が上野さんに代わった。
4. [2025-06-20] 合唱部の部長を江口さんにする話が出たが、やめることになった。
{"1":"青木さん","2":"なし","3":"上野さん","4":"なし"}"""

COUNT_SYSTEM = """メモを1件ずつ確認し、「調べること」がその日に実際に起きたという記録かどうかを「はい」「いいえ」で答えます。

例
調べること: 体育館で雨漏りがあった
1. [2025-04-02] 体育館で雨漏り。バケツを置いて対応した。
2. [2025-05-10] 体育館の床を掃除した。
3. [2025-06-01] 体育館の入口付近に雨水が垂れてきた。修理済み。
{"1":"はい","2":"いいえ","3":"はい"}"""

CHECK_SYSTEM = """メモに書かれた内容から、問いの答えがその通りだと言えるかを「はい」「いいえ」で答えます。
案や検討だけで決まらなかったこと、別の人や別の件の話、別の役割の話は「いいえ」です。

メモ: 合唱部の部長が上野さんに代わった。
問い: 合唱部の部長は誰か
答え: 上野さん
{"ok":"はい"}
メモ: 合唱部の部長を江口さんにする話が出たが、やめることになった。
問い: 合唱部の部長は誰か
答え: 江口さん
{"ok":"いいえ"}
メモ: 合唱部の楽譜を石田さんが整理した。
問い: 合唱部の部長は誰か
答え: 石田さん
{"ok":"いいえ"}"""
YES_NO = {"enum": ["はい", "いいえ"]}
CHECK_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ok"], "properties": {"ok": YES_NO}}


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
    batch_records: int = 6
    max_batches: int = 6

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
        """One step, or two when the question first needs somebody or something identified.
        A second step has no `about`: it is about whatever the first step finds."""
        plan = self.model.complete(PLAN_SYSTEM, f"質問: {question}", PLAN_SCHEMA, 200)
        ask = re.sub(r"[＜<]1[＞>]", "＜1＞", plan["ask"])
        last = {"ask": ask, "about": plan["about"], "pick": plan["pick"]}
        if plan["first"].strip() in ("", NONE) or "＜1＞" not in ask:
            return [last]
        return [{"ask": plan["first"], "about": plan["about"], "pick": LATEST}, {**last, "about": ""}]

    def _read(self, step: dict[str, Any]) -> list[dict[str, str]]:
        """Read ranked records in batches. One value: stop at the first batch that has it.
        Counting, adding, listing: stop at the first batch that adds nothing."""
        ranked = self.memory.search(step["ask"])
        named = [k for k in ranked if normalize(step["about"]) in normalize(self.memory.records[k]["text"])]
        ranked = named or ranked  # records that name the subject, if any do
        single, findings = step["pick"] in (LATEST, FIRST), []
        for start in range(0, min(len(ranked), self.batch_records * self.max_batches), self.batch_records):
            found = self._extract(step, sorted(ranked[start:start + self.batch_records]))
            if single:
                found = self._confirm(step, found)
            findings += found
            if bool(found) == single:
                break
        return findings

    def _extract(self, step: dict[str, Any], keys: list[str]) -> list[dict[str, str]]:
        records = [self.memory.records[key] for key in keys]
        numbers = [str(n) for n in range(1, len(keys) + 1)]
        counting = step["pick"] == COUNT
        cell = YES_NO if counting else {"type": "string", "maxLength": 40}
        reply = self.model.complete(
            COUNT_SYSTEM if counting else READ_SYSTEM,
            f"調べること: {step['ask']}\n" + "\n".join(
                f"{n}. [{r['date']}] {r['text']}" for n, r in zip(numbers, records)),
            {"type": "object", "additionalProperties": False, "required": numbers,
             "properties": {n: cell for n in numbers}}, 400)
        findings = []
        for number, key, record in zip(numbers, keys, records):
            value = reply[number].strip()
            if counting:
                value = record["text"][:40] if value == "はい" else ""
            # A value that is not in the record was invented or misattributed.
            if value and value != NONE and normalize(value) in normalize(record["text"]):
                findings.append({"record": key, "value": value})
        return findings

    def _confirm(self, step: dict[str, Any], findings: list[dict[str, str]]) -> list[dict[str, str]]:
        """Check the finding that would become the answer on its own; drop it and try the next if it fails."""
        end = 0 if step["pick"] == FIRST else -1
        while findings:
            text = self.memory.records[findings[end]["record"]]["text"]
            reply = self.model.complete(
                CHECK_SYSTEM, f"メモ: {text}\n問い: {step['ask']}\n答え: {findings[end]['value']}", CHECK_SCHEMA, 20)
            if reply["ok"] == "はい":
                break
            findings.pop(end)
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
