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
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from surge_adapter.thought_memory import (
    COUNT, FIRST, LATEST, LIST, PICKS, SUM, ThoughtMemory, normalize)

NONE = "なし"
NOT_FOUND = {"found": False, "answer": "記録にありません"}


@dataclass(frozen=True)
class Prompt:
    """A rule, worked examples shown to the model as earlier turns, and the shape of the reply."""
    rule: str
    examples: tuple[tuple[str, dict[str, Any]], ...]
    schema: dict[str, Any]
    max_tokens: int

    def messages(self, user: str) -> list[dict[str, str]]:
        turns = [{"role": "system", "content": self.rule}]
        for asked, reply in self.examples:
            turns += [{"role": "user", "content": asked},
                      {"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)}]
        return turns + [{"role": "user", "content": user}]


def shape(**properties: Any) -> dict[str, Any]:
    """Object schema with every field required; an int is the length limit of a string."""
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": {
        k: {"type": "string", "maxLength": v} if isinstance(v, int) else v for k, v in properties.items()}}


# Examples are about a school on purpose: they show the format, not business vocabulary.
_NOTES = """情報:
- [2025-04-02] 合唱部の部長は青木さん。発表会は9月3日に決まった。
- [2025-06-01] 合唱部の部長が上野さんに代わった。
質問: """
ANSWER = Prompt(
    "業務メモをもとに質問に答えます。渡された情報だけを根拠にします。"
    "日付の新しい情報が古い情報を上書きします。案だけで決まらなかったことは答えにしません。"
    "[ ] の中はメモを書いた日です。answer には答えだけを短く書き、情報の中に答えがなければ「なし」と書きます。",
    ((_NOTES + "合唱部の今の部長は誰ですか?", {"answer": "上野さん"}),
     (_NOTES + "合唱部の部費はいくらですか?", {"answer": NONE}),
     (_NOTES + "合唱部の発表会はいつですか?", {"answer": "9月3日"})),
    shape(answer=200), 200)

_NUMBER = "[0-9〇一二三四五六七八九十]"
_NAME = "(?![0-9]+[^、。]{0,12}[月日円]$)(?![0-9-]+番?$).*(?<!さん)(?<!様)(?<!氏)"  # no date, number or person
# What a value has to look like. Loose on purpose: this only drops obvious mix-ups.
FORMS = {
    "人": re.compile("[^0-9]+"),
    "会社": re.compile(_NAME),
    "場所": re.compile(_NAME),
    "日時": re.compile(f".*(?:{_NUMBER} *[年月日時/:-]|曜|旬|月末|週).*"),
    "金額": re.compile(f"(?!.*月).*{_NUMBER}.*"),
    "番号": re.compile(f"(?!.*[月円]).*{_NUMBER}.*"),
    "ほか": re.compile(".*"),
}

KIND = Prompt(
    "質問の組み立てを見分けます。\n"
    "path: 質問がたどる順に、人名や件名、途中の役割、知りたいことを並べる。"
    "途中に別の人や物をはさまない質問なら2つ、はさむ質問なら3つ。最初の人名や件名は、そのまま書き写す。"
    "「今の」「当初の」のような時期の言葉は付けない。\n"
    "form: 知りたいことの種類。人、会社、場所、日時、金額、番号、ほか\n"
    "pick: 最新=今の値や決まっている値 最初=変更される前の値 件数=何回・何件あったか "
    "合計=全部足した金額や量 一覧=経緯や一覧",
    (("質問: 会報の締め切りはいつですか?", {"path": ["会報", "締め切り"], "form": "日時", "pick": LATEST}),
     ("質問: 合唱部の今の部長の誕生日はいつですか?", {"path": ["合唱部", "部長", "誕生日"], "form": "日時", "pick": LATEST}),
     ("質問: 体育館の雨漏りは今までに何回ありましたか?", {"path": ["体育館", "雨漏りの回数"], "form": "番号", "pick": COUNT}),
     ("質問: 図書室の本はどの店から買いましたか?", {"path": ["図書室", "本を買った店"], "form": "会社", "pick": LATEST}),
     ("質問: 花壇の当番は、もともと誰でしたか?", {"path": ["花壇", "当番"], "form": "人", "pick": FIRST}),
     ("質問: 発表会は、当初どこで開くはずでしたか?", {"path": ["発表会", "開く場所"], "form": "場所", "pick": FIRST}),
     ("質問: 園芸部をいままとめている部長は、どのクラスの人ですか?",
      {"path": ["園芸部", "部長", "クラス"], "form": "ほか", "pick": LATEST}),
     ("質問: 合唱部の顧問がいる部屋を教えてください。",
      {"path": ["合唱部", "顧問", "部屋"], "form": "場所", "pick": LATEST}),
     ("質問: 合唱部の交流相手の学校名を教えてください。", {"path": ["合唱部", "交流相手の学校"], "form": "ほか", "pick": LATEST}),
     ("質問: 変更後の球技大会の日程はどうなりましたか?",
      {"path": ["球技大会", "日程"], "form": "日時", "pick": LATEST}),
     ("質問: 石田さんの本の購入費は全部でいくらですか?", {"path": ["石田さん", "本の購入費"], "form": "金額", "pick": SUM}),
     ("質問: 体育祭の予算は今いくらですか?", {"path": ["体育祭", "予算"], "form": "金額", "pick": LATEST}),
     ("質問: 文化祭の会場はどう変わってきましたか?", {"path": ["文化祭", "会場の移り変わり"], "form": "場所", "pick": LIST}),
     ("質問: 3年2組の担任の先生に電話したいのですが、番号は何番ですか?",
      {"path": ["3年2組", "担任の先生", "電話番号"], "form": "番号", "pick": LATEST}),
     ("質問: 青木さんの住所はどこですか?", {"path": ["青木さん", "住所"], "form": "場所", "pick": LATEST})),
    shape(path={"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "string", "maxLength": 40}},
          form={"enum": list(FORMS)}, pick={"enum": list(PICKS)}), 120)

READ = Prompt(
    "メモ1件に、質問の答えになる言葉が書かれているかを調べます。"
    "書かれていれば、その言葉だけをメモのまま短く書き写します。質問と言い方が違っても、意味が同じなら書き写します。書かれていなければ「なし」と書きます。"
    "別の人や別の件の話、案だけで決まらなかった話は「なし」です。値が変わったときは、変わった後の値だけを書きます。",
    (("質問: 合唱部の今の部長は誰ですか?\nメモ: 合唱部の部長が上野さんに代わった。", {"answer": "上野さん"}),
     ("質問: 合唱部の今の部長は誰ですか?\nメモ: 合唱部の楽譜を石田さんが整理した。", {"answer": NONE}),
     ("質問: 発表会はいつですか?\nメモ: 発表会は9月3日ではなく9月10日になった。", {"answer": "9月10日"}),
     ("質問: 発表会はいつですか?\nメモ: 発表会を10月1日にする話が出たが、やめることになった。", {"answer": NONE}),
     ("質問: 石田さんの本の購入費は全部でいくらですか?\nメモ: 石田さんが本を購入。代金は2,400円。",
      {"answer": "2,400円"}),
     ("質問: 青木さんの教室はどこですか?\nメモ: 青木さんが2組の教室へ手伝いに行った。", {"answer": NONE}),
     ("質問: 石田さんの家はどの町ですか?\nメモ: 石田さんが川上町へ合宿に行った。費用は800円。", {"answer": NONE}),
     ("質問: 部費は今いくらですか?\nメモ: 部費が500円から600円に上がった。", {"answer": "600円"}),
     ("質問: 楽器を直してくれたのはどこの店ですか?\nメモ: 楽器の修理先は北町楽器。係は石田さん。",
      {"answer": "北町楽器"}),
     ("質問: 図書室の本はどの店から買いましたか?\nメモ: 図書室の本が南町書店から届いた。係は青木さん。",
      {"answer": "南町書店"})),
    shape(answer=40), 60)

HAPPENED = Prompt(
    "質問で数えたい出来事が、メモ1件に書かれているかを「はい」「いいえ」で答えます。",
    (("質問: 体育館の雨漏りは今までに何回ありましたか?\nメモ: 体育館で雨漏り。バケツを置いて対応した。",
      {"answer": "はい"}),
     ("質問: 体育館の雨漏りは今までに何回ありましたか?\nメモ: 体育館の床を青木さんが掃除した。",
      {"answer": "いいえ"}),
     ("質問: 図書室の本の紛失は何件ですか?\nメモ: 図書室の本の並べ方を見直すことになった。",
      {"answer": "いいえ"}),
     ("質問: 図書室の本の紛失は何件ですか?\nメモ: 図書室で本がなくなっていると連絡。石田さんが見つけて棚に戻した。",
      {"answer": "はい"})),
    shape(answer={"enum": ["はい", "いいえ"]}), 20)

CONFIRM = Prompt(
    "メモ1件が、内容の文と同じことを伝えているかを「はい」「いいえ」で答えます。言い方は違ってもかまいません。",
    (("内容: 合唱部の部長は上野さん\nメモ: 上野さんが合唱部を引っ張っていくことになった。", {"answer": "はい"}),
     ("内容: 合唱部の部長は石田さん\nメモ: 合唱部の楽譜を石田さんが整理した。", {"answer": "いいえ"}),
     ("内容: 青木さんの教室は音楽室\nメモ: 青木さんが音楽室へ片付けに行った。", {"answer": "いいえ"}),
     ("内容: 青木さんの教室は2組\nメモ: 青木さんは今月から2組で授業を受けている。", {"answer": "はい"}),
     ("内容: 発表会の会場は体育館\nメモ: 発表会は体育館で開くことになった。", {"answer": "はい"}),
     ("内容: 園芸部の顧問は田村さん\nメモ: 園芸部の花壇に水が出ないと連絡。田村さんが直した。", {"answer": "いいえ"})),
    shape(answer={"enum": ["はい", "いいえ"]}), 20)

REPHRASE = Prompt(
    "質問の中の言葉を、業務メモに出てきそうな別の言葉に言い換えます。意味が同じ言葉だけを、3つまで挙げます。"
    "「会社」「人」のように種類しか言わない言葉は、質問での役割を表す言葉にします。",
    (("質問: 講演会はどの団体の企画ですか?\n言葉: 団体", {"words": ["主催者", "企画元", "依頼元"]}),
     ("質問: 図書室の本を納めている業者はどこですか?\n言葉: 業者", {"words": ["購入先", "仕入先", "書店"]}),
     ("質問: 合唱部を引っ張っているのは誰ですか?\n言葉: 引っ張っている人", {"words": ["部長", "代表", "リーダー"]}),
     ("質問: 発表会はいつ開かれますか?\n言葉: 開かれる日", {"words": ["開催日", "日程", "本番の日"]})),
    shape(words={"type": "array", "maxItems": 3, "items": {"type": "string", "maxLength": 20}}), 60)

# A question without any of these cannot be asking for a number of things ...
QUANTITY = re.compile("何|いく|数|計|総|全部|足|トータル")
# ... and these tell a number of times from a total, and a total from one amount.
TIMES = re.compile("何回|何件|回数|件数")
TOTAL = re.compile("合|計|総|全部|全て|すべて|足|トータル|今まで|これまで|使った")
# A question without any of these cannot be asking for a list or a course of events.
LISTING = re.compile("変|経緯|推移|移り|履歴|歴代|流れ|これまで|今まで|一覧|全部|全て|すべて|それぞれ|挙げ|並べ")
# A single record says what was decided, not that it was the first decision.
COUNTED = re.compile("(?:が?(?:発生|起き|出)(?:した|た))?の?(?:件数|回数|数)$")
# Says what an amount or a date is called or when it held, not which one is asked for.
BARE_KIND = re.compile("(?:(?:直近|最新|現在|今)の)?(?:金額|額|日付|日にち|予定日?|(?:スタート|開始)(?:時|時点)?)")
# Asks for the value before any change.
EARLIEST = re.compile("当初|初め|はじめ|最初|もともと|元々|変更前|(?:開始|スタート)時")
WORD = re.compile("[一-龠々]{2,}|[ァ-ヶー]{2,}")
WHEN = re.compile("^(?:現在の|今の|いまの|現(?!場|金|在|物|地|状)|変更前|当初|最初|初め|はじめ|元々|もともと|元)の?")


class ChatModel(Protocol):
    def complete(self, prompt: Prompt, user: str) -> dict[str, Any]: ...


@dataclass
class LocalChatModel:
    """Schema-constrained calls to a local OpenAI-compatible server (llama-server)."""
    base_url: str = "http://127.0.0.1:8080"
    timeout: float = 600.0
    template_kwargs: dict[str, Any] = field(default_factory=lambda: {"enable_thinking": False})
    extra_tokens: int = 0  # room for a model that reasons before it replies
    calls: list[dict[str, Any]] = field(default_factory=list)

    def complete(self, prompt: Prompt, user: str) -> dict[str, Any]:
        body = {
            "messages": prompt.messages(user), "temperature": 0,
            "max_tokens": prompt.max_tokens + self.extra_tokens, "cache_prompt": True,
            "chat_template_kwargs": self.template_kwargs,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "reply", "strict": True, "schema": prompt.schema}}}
        reply = self._post(json.dumps(body, ensure_ascii=False).encode("utf-8"))
        choice = reply["choices"][0]
        self.calls.append({"reply": choice["message"]["content"], **reply.get("timings", {})})
        try:
            return json.loads(choice["message"]["content"])
        except json.JSONDecodeError as exc:  # cut off by max_tokens
            raise ValueError("MODEL_REPLY_TRUNCATED") from exc

    def _post(self, body: bytes) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url.rstrip("/") + "/v1/chat/completions", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read())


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


def shown(name: str) -> str:
    """A name as it is written in a question: people as they are, anything else in quotes."""
    name = name.strip("「」")
    return name if name.endswith(("さん", "様", "氏")) else f"「{name}」"


def one_side(pick: str, value: str, text: str = "") -> str:
    """Of a change such as "8月2日から9月1日", keep the side the step asks for, also when only the
    other side was copied from the text."""
    amount = r"\d[\d,]*(?:[年月日時分万千円%]\d*)*"
    end = r"(?![\d年月日時分万千円%])"
    for old, new in re.findall(f"({amount})(?:から(?={amount}{end}[にへ])|ではなく、?|→)({amount}){end}", text):
        if value == (new if pick == FIRST else old):
            return old if pick == FIRST else new
    change = re.fullmatch(r"(.*\d.*?)(?:から|ではなく|→)(.*\d.*)", value)
    return value if change is None else change[1] if pick == FIRST else change[2]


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
        answer = self._work_out(run, question, plan)
        self.memory.add_answer(run, answer)
        return {**answer, "run": run, "reused": False}

    def _work_out(self, run: str, question: str, plan: list[dict[str, Any]]) -> dict[str, Any]:
        """Follow the plan, and think again in other ways when it finds nothing."""
        done = iter(self.memory.steps(run))  # finished before a restart
        last, value = self._follow(run, question, plan, done)
        if value is None and plan[-1]["pick"] in (LATEST, FIRST):
            for other in self._second_look(question, plan, last["about"]):
                again, value = self._follow(run, question, other, done)
                if value is not None:
                    last = again
                    break
        return self._answer(question, last, value)

    def _follow(self, run: str, question: str, plan: list[dict[str, Any]], done: Any
                ) -> tuple[dict[str, Any], str | None]:
        """Work through the steps of one plan. Returns the last step and what it found."""
        first = last = value = None
        for planned in plan:
            if planned["follows"] and value is None:
                continue  # the step it builds on found nothing
            if last and not planned["follows"] and self.memory.findings(first["id"]):
                break  # the detour worked, whatever it led to; no fallback
            last = next(done, None) or self.memory.add_step(
                run, len(self.memory.steps(run)), planned["ask"].replace("＜1＞", value or ""),
                planned["about"] or value, planned["pick"])
            first = first or last
            if not last["read"]:  # new, or left open by a crash
                self.memory.add_findings(last, self._read(question, last, planned["form"], planned["wanted"]))
            value = resolve(last["pick"], self.memory.findings(last["id"]))
        return last, value

    def _second_look(self, question: str, plan: list[dict[str, Any]], about: str) -> Iterator[list[dict[str, Any]]]:
        """Other ways to get at something that was not found: through somebody the question
        mentions in passing, and under other names. `about` is as far as the plan got."""
        direct = {**plan[-1], "about": about}
        wanted, tried = direct["wanted"], {planned["wanted"] for planned in plan}
        rest = normalize(question).split(normalize(about))[-1].strip("「」のはをが?")
        texts = [text for text in (normalize(r["text"]) for r in self.memory.records.values())
                 if normalize(about) in text]
        words = [w for w in dict.fromkeys(WORD.findall(question.replace(about, "")))
                 if not any(w in t or t in w for t in tried) and any(normalize(w) in text for text in texts)]
        if about != plan[-1]["about"]:
            words = []  # the detour was already made
        owner, _, thing = wanted.partition("の")
        if owner and thing and not words and about == plan[-1]["about"]:  # two things taken for one
            yield self._detour(about, owner, thing, direct["pick"], direct["form"])
        for word in words[:2] if wanted else []:
            yield self._detour(about, word, wanted, direct["pick"], direct["form"])
        # "社名" alone says little; "お客様の社名" says whose
        phrase = re.search(f"[^「」、。のはがをに]+の{re.escape(wanted)}", question) if wanted else None
        phrase = phrase[0] if phrase else wanted or rest
        try:
            others = self.model.complete(REPHRASE, f"質問: {question}\n言葉: {phrase}")["words"]
        except ValueError:  # cut off
            others = []
        for word in others[:3]:
            word = word.strip()
            if word and word != wanted:
                yield [{**direct, "ask": f"{shown(about)}の{word}は何ですか?", "wanted": word}]

    @staticmethod
    def _detour(about: str, through: str, wanted: str, pick: str, form: str) -> list[dict[str, Any]]:
        return [{"ask": f"{shown(about)}の今の{through}は誰ですか?", "about": about, "wanted": through,
                 "pick": LATEST, "form": "人", "follows": False},
                {"ask": f"＜1＞の{wanted}は何ですか?", "about": "", "wanted": wanted, "pick": pick,
                 "form": form, "follows": True}]

    def _plan(self, question: str) -> list[dict[str, Any]]:
        """Ask the question as it stands, unless it goes through somebody or something unnamed.
        Then find that first and ask about it, or fall back to the question if it is not found."""
        kind = self.model.complete(KIND, f"質問: {question}")
        path, quoted = kind["path"], re.findall("「(.+?)」", question)
        if len(quoted) == 1:  # the one name in quotes is where the question starts
            path = next((path[i:] for i, name in enumerate(path[:-1]) if name.strip("「」") == quoted[0]), path)
            if path[0].strip("「」") != quoted[0] and path[0].strip("「」") in quoted[0]:  # cut into pieces
                path = [quoted[0], *[name for name in path if name not in quoted[0]]]
                path += [""] * (2 - len(path))  # what is asked for got lost; the question still says it
        about, *through, wanted = path
        through = [WHEN.sub("", name) or name for name in through]
        wanted = WHEN.sub("", wanted) or wanted
        if through and BARE_KIND.fullmatch(wanted):
            wanted = through.pop()
        pick, form = kind["pick"], kind["form"]
        asked = re.sub("「.+?」", "", question)  # names say nothing about the kind of question
        if TIMES.search(wanted) or pick == SUM and TIMES.search(asked):
            pick = COUNT
        if pick == COUNT and not QUANTITY.search(asked) or pick == SUM and not TOTAL.search(asked):
            pick = LATEST
        if pick == LATEST and not through and EARLIEST.search(asked):
            pick = FIRST
        if pick == LIST and not LISTING.search(asked):
            pick = LATEST
        if pick == SUM:
            form = "ほか"  # total() checks amounts itself
        ask = f"{shown(about)}の{wanted}は何ですか?" if pick == FIRST and not through and wanted else question
        direct = {"ask": ask, "about": about, "wanted": wanted, "pick": pick, "form": form, "follows": False}
        if not through or pick not in (LATEST, FIRST):
            return [direct]
        return [*self._detour(about, through[0], wanted, pick, form), direct]

    def _read(self, question: str, step: dict[str, Any], form: str, wanted: str) -> list[dict[str, str]]:
        """Read the best-ranked records one at a time; small models mix up records read together."""
        ranked = self.memory.search(step["ask"])
        named = [k for k in ranked if normalize(step["about"]) in normalize(self.memory.records[k]["text"])]
        ranked = named or ranked  # records that name the subject, if any do
        single, counting = step["pick"] in (LATEST, FIRST), step["pick"] == COUNT
        # Unless it offers a choice, a question does not contain its own answer.
        given = "" if re.search("どちら|どっち|どれ", question) else normalize(question)
        findings, misses = [], 0
        for _ in range(min(len(ranked), self.max_records if single else self.max_listed)):
            key = ranked.pop(0)
            text = self.memory.records[key]["text"]
            if counting:
                value = text[:40] if self._happened(step, text, wanted) else NONE
            else:
                value = self.model.complete(READ, f"質問: {step['ask']}\nメモ: {text}")["answer"].strip()
            # A value that is not in the record was invented, one from the question is no news,
            # and a person is not a date.
            fits = counting or FORMS[form].fullmatch(unicodedata.normalize("NFKC", value))
            if (value and value != NONE and fits and normalize(value) in normalize(text)
                    and normalize(value) != normalize(step["about"]) and (counting or normalize(value) not in given)):
                findings.append({"record": key, "value": one_side(step["pick"], value, text) if single else value})
                if len(findings) == 1:
                    ranked = self._alike(text, ranked)
                misses = 0
            else:
                misses += 1
                if not single and misses >= self.patience:
                    break
        mixable = form not in ("日時", "金額", "番号")
        return self._settle(step, findings, wanted) if single and mixable else findings

    def _settle(self, step: dict[str, Any], findings: list[dict[str, str]], wanted: str) -> list[dict[str, str]]:
        """When records disagree, the one that decides must really be about what is asked: who fixed
        something is not who is in charge of it. One that uses the very word is trusted, and so is one
        that mentions another of the values, as a change does. Not for dates and amounts: small models
        rarely confuse those and turn down good records."""
        if not wanted or len({normalize(f["value"]) for f in findings}) < 2:
            return findings
        ordered = sorted(findings, key=lambda f: f["record"], reverse=step["pick"] == LATEST)
        for passed, finding in enumerate(ordered):
            text = self.memory.records[finding["record"]]["text"]
            known = {normalize(wanted), *(normalize(f["value"]) for f in findings)} - {normalize(finding["value"])}
            if any(word in normalize(text) for word in known) or self.model.complete(
                    CONFIRM, f"内容: {shown(step['about'])}の{wanted}は{finding['value']}\nメモ: {text}")["answer"] == "はい":
                return ordered[passed:]
        return findings  # none is; the reading stands

    def _happened(self, step: dict[str, Any], text: str, wanted: str) -> bool:
        """Whether one record reports what is being counted. When the model and the plain word
        disagree, the model is asked once more in plain words."""
        said = self.model.complete(HAPPENED, f"質問: {step['ask']}\nメモ: {text}")["answer"] == "はい"
        thing = normalize(COUNTED.sub("", wanted))
        if not thing or said == (thing in normalize(text)):
            return said
        ask = f"{shown(step['about'])}の{COUNTED.sub('', wanted)}は何件ありましたか?"
        return self.model.complete(HAPPENED, f"質問: {ask}\nメモ: {text}")["answer"] == "はい"

    def _alike(self, text: str, ranked: list[str]) -> list[str]:
        """Take turns between the ranking for the question and the one for the record that answered
        it: other records on the matter share its words, which need not be the question's."""
        left = set(ranked)
        alike = [k for k in self.memory.search(text) if k in left]
        return list(dict.fromkeys([k for pair in zip(alike, ranked) for k in pair] + ranked))

    def _answer(self, question: str, step: dict[str, Any], value: str | None) -> dict[str, Any]:
        """Return the settled value as is; only open-ended lists need the model to word them."""
        findings = self.memory.findings(step["id"])
        if not findings:
            return dict(NOT_FOUND)
        if value is not None and step["pick"] != LIST:
            return {"found": True, "answer": value}
        return self._word(question, [step])

    def _word(self, question: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        notes = "\n".join(f"- [{f['date']}] {step['ask']} → {f['value']}"
                          for step in steps for f in self.memory.findings(step["id"]))
        return as_answer(self.model.complete(ANSWER, f"情報:\n{notes}\n質問: {question}"))
