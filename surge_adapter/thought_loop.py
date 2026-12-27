"""Answer a question over records that do not fit in a small LLM's context.

The code owns the loop. The model only makes narrow choices, each in one short
call: what to look up next, what a handful of records say about it, and how to
word the answer. SURGE holds everything in between.
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from surge_adapter.thought_memory import MODES, ThoughtMemory, normalize

NOT_FOUND = {"found": False, "answer": "記録にありません"}

ANSWER_SYSTEM = (
    "あなたは業務メモをもとに質問に答える係です。渡された情報だけを根拠にします。"
    "日付の新しい情報が古い情報を上書きします。検討中や見送りになった案は決定ではありません。"
    "答えが情報の中にあれば found を true にし、answer に答えだけを短く書きます。"
    "答えが情報の中になければ found を false にします。")
ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["found", "answer"],
    "properties": {"found": {"type": "boolean"}, "answer": {"type": "string", "maxLength": 200}}}

PLAN_SYSTEM = (
    "あなたは業務メモを調べる計画を立てる係です。質問に答えるために、次に調べることを1つだけ決めます。\n"
    "- question: 次に調べること。人名や案件名を省略せずに書く。\n"
    "- keywords: メモの検索に使う言葉。固有名詞と、言い換えも含める。\n"
    "- mode: latest=今の値を1つ知りたい / history=最初の値や変更の経緯を知りたい / "
    "all=件数や合計のために当てはまるものを全部集めたい\n"
    "質問に別の質問の答えが必要なときは、先に必要なほうを調べます。"
    "例:「A案件の担当者の電話番号は?」なら、先に「A案件の担当者は誰か」を調べ、次に「(その人)の電話番号」を調べます。\n"
    "調査済みの内容だけで質問に答えられるなら done を true にします。")
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["done", "question", "keywords", "mode"],
    "properties": {
        "done": {"type": "boolean"},
        "question": {"type": "string", "maxLength": 80},
        "keywords": {"type": "array", "minItems": 1, "maxItems": 5,
                     "items": {"type": "string", "maxLength": 20}},
        "mode": {"enum": list(MODES)}}}

READ_SYSTEM = (
    "あなたは業務メモから答えを抜き出す係です。調べることに直接答えているメモだけを選び、"
    "no にメモの番号、value に答えの部分をメモの言葉のまま短く書き写します。"
    "別の案件や別の人のメモ、検討中や見送りになった案は選びません。"
    "当てはまるメモがなければ findings を空にします。")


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
        self.calls.append({"finish": choice["finish_reason"], **reply.get("timings", {})})
        try:
            return json.loads(choice["message"]["content"])
        except json.JSONDecodeError as exc:  # cut off by max_tokens
            raise ValueError("MODEL_REPLY_TRUNCATED") from exc


def total(values: list[str]) -> str | None:
    """Sum amounts such as 12,000円 or 3万円 when every value is one amount in one unit."""
    amounts, units = [], set()
    for value in values:
        match = re.fullmatch(r"\D*?(\d[\d,]*(?:\.\d+)?)(万|千)?([^\d\s]*)",
                             unicodedata.normalize("NFKC", value).strip())
        if not match:
            return None
        scale = {"万": 10000, "千": 1000, None: 1}[match[2]]
        amounts.append(float(match[1].replace(",", "")) * scale)
        units.add(match[3])
    if not amounts or len(units) != 1:
        return None
    return f"{sum(amounts):,.10g}".replace(",", "") + units.pop()


@dataclass
class ThoughtLoop:
    model: ChatModel
    memory: ThoughtMemory
    max_steps: int = 3
    batch_records: int = 10
    max_batches: int = 4  # only "all" steps read past the first batch

    def run(self, question: str) -> dict[str, Any]:
        run = self.memory.run_id(question)
        finished = self.memory.answer(run)
        if finished is not None:
            return {**finished, "run": run, "reused": True}
        while True:
            steps = self.memory.steps(run)
            for step in steps:  # normally one, or whatever a crash left open
                if not step["read"]:
                    self.memory.add_findings(step["id"], self._read(step))
            if len(steps) >= self.max_steps:
                break
            step = self._plan(question, steps)
            if step is None:
                break
            self.memory.add_step(run, len(steps), step)
        answer = self._answer(question, self.memory.steps(run))
        self.memory.add_answer(run, answer)
        return {**answer, "run": run, "reused": False}

    def _plan(self, question: str, steps: list[dict[str, Any]]) -> dict[str, Any] | None:
        plan = self.model.complete(
            PLAN_SYSTEM, f"質問: {question}\n\n調査済み:\n{self._notes(steps) or 'まだ何も調べていません。'}",
            PLAN_SCHEMA, 200)
        asked = {normalize(s["question"]) for s in steps}
        if steps and (plan["done"] or normalize(plan["question"]) in asked):
            return None
        return {key: plan[key] for key in ("question", "keywords", "mode")}

    def _read(self, step: dict[str, Any]) -> list[dict[str, str]]:
        ranked = self.memory.search(" ".join([step["question"], *step["keywords"]]))
        findings: list[dict[str, str]] = []
        for batch in range(self.max_batches if step["mode"] == "all" else 1):
            keys = sorted(ranked[batch * self.batch_records:(batch + 1) * self.batch_records])
            if not keys:
                break
            found = self._extract(step["question"], keys)
            findings += found
            if not found:
                break
        return findings

    def _extract(self, question: str, keys: list[str]) -> list[dict[str, str]]:
        lines = [f"{n}. [{self.memory.records[k]['date']}] {self.memory.records[k]['text']}"
                 for n, k in enumerate(keys, 1)]
        schema = {"type": "object", "additionalProperties": False, "required": ["findings"],
                  "properties": {"findings": {"type": "array", "maxItems": len(keys), "items": {
                      "type": "object", "additionalProperties": False, "required": ["no", "value"],
                      "properties": {"no": {"enum": list(range(1, len(keys) + 1))},
                                     "value": {"type": "string", "maxLength": 60}}}}}}
        reply = self.model.complete(
            READ_SYSTEM, "メモ:\n" + "\n".join(lines) + f"\n\n調べること: {question}", schema, 500)
        kept: dict[str, dict[str, str]] = {}
        for item in reply["findings"]:
            key, value = keys[item["no"] - 1], item["value"].strip()
            # A value that is not in the record was invented or misattributed.
            if value and normalize(value) in normalize(self.memory.records[key]["text"]):
                kept.setdefault(key, {"record": key, "value": value})
        return list(kept.values())

    def _notes(self, steps: list[dict[str, Any]]) -> str:
        blocks = []
        for step in steps:
            findings = self.memory.findings(step["id"])
            lines = [f"■ {step['question']}"]
            if not findings:
                lines.append("- 該当するメモは見つかりませんでした")
            for item in findings:
                mark = "" if step["mode"] != "latest" else "（現在の値）" if item["current"] else "（古い値）"
                lines.append(f"- [{item['date']}] {item['value']}{mark}")
            if step["mode"] == "all" and findings:
                amount = total([f["value"] for f in findings])
                lines.append(f"- 件数: {len(findings)}件" + (f"、合計: {amount}" if amount else ""))
            blocks.append("\n".join(lines))
        return "\n".join(blocks)

    def _answer(self, question: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        if not any(self.memory.findings(step["id"]) for step in steps):
            return dict(NOT_FOUND)
        return self.model.complete(
            ANSWER_SYSTEM, f"情報:\n{self._notes(steps)}\n\n質問: {question}", ANSWER_SCHEMA, 200)
