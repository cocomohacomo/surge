"""Notice when a dated note replaces, or disagrees with, an earlier one.

Rules read simple facts out of Japanese notes ("the sales meeting is on
Tuesday") and compare facts about the same thing. No model is involved, so the
result is repeatable and each finding can be traced to words in the notes.

update    the newer note says the value changed, or was newly decided
conflict  the notes disagree and neither says which is right
Plans that were only discussed, or dropped, never replace anything.

The rules prefer silence to a wrong alarm: when it is not clear that two notes
are about the same thing, nothing is reported.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

from surge_adapter.context_retrieval import ContextRetriever
from surge_adapter.semantic_core_bridge import SemanticCoreBridge

RULES = "v1"  # part of every stored id; raise it when the rules change
UPDATE, CONFLICT = "update", "conflict"
LONGEST_SENTENCE = 300  # longer ones do not state one simple fact, and are slow to read
LOOK_BACK = 50  # how many earlier facts about one subject are compared with a new one
COMMIT_GROUPS = 200  # the Core limits how much one transaction may hold

CHANGE = re.compile(
    r"変更(?![のはがをもな申点])|変わ(?!りな|らな)|変え|異動|転勤|代わ|替わ|替え|切り替|切替|延期|延長|延び|延ば|後ろ倒|前倒|繰り上|繰り下|"
    r"ずら|ずれ(?!が)|動かし|移(?:した|す|り|る|動)|改め|改定|見直し(?!を|が|は|の)|引き上げ|引き下げ|値上げ|値下げ|増額|減額|増え|増や|"
    r"減っ|減ら|拡大|縮小|緩和|交代|交替|引き継|後任|訂正|修正し|正しくは|ではなく|じゃなく|でなく|リスケ|振り替|取り直|差し替え|遅ら(?!な)|早(?:め(?:る|た|て)|ま)|上が[りるっ]|下が[りるっ]|今後|これからは|戻(?:す|し|った|り)|→")
FROM_NOW = re.compile(r"(?:\d{1,2}月|今月|来月|来週|今日|本日|明日|\d{1,2}日)(?:から|より|付で)")
DECIDED = re.compile(r"(?:に|と)な(?:っ(?!て[いおる])|り|る)|でいいことに|でよいことに|に(?:する|した|します|しました)(?=$|こと|と決|予定)|ことにし|に(?:決ま|決め|決定|確定)")
PROPOSAL = re.compile(
    r"案(?:が|も|を|と|で|は)|提案|検討|かも|(?:し|せ|り|げ|え|け|き|み)たい|ないか|打診|希望|見送|断(?:った|られ)|しないこと|"
    r"話(?:が|も)?(?:出|ある|あった)|話題|未定|決まっていな|決まらな|未決|仮に|可能性|できれば|\?")
CANCEL = re.compile(r"(中止|取りやめ|取り止め|キャンセル|廃止|白紙)(?!に?(?:しな|なら|せ))")

ROLE = re.compile(r"(?:担当|担当者|責任者|窓口|リーダー|主任|課長|部長|社長|店長|承認者|講師|司会|幹事|当番|後任|係|役員|議長|代表|相手|(?<!参加)(?<!候補)(?<!申込)(?<!利用)(?<!来場)(?<!応募)(?<!受講)者)$")
DEADLINE = re.compile(r"(?:納期|締切|期限|納品日|公開日|発売日?|リリース)$")
NUMBER_HEAD = re.compile(r"(?:番号|内線|電話|コード|ID)$")
AMOUNT_HEAD = re.compile(
    r"(?:価格|値段|料金|費用|予算|額|会費|単価|代金|料|月謝|家賃|重さ|長さ|高さ|広さ|定員|人数|枠|期間|年数|上限|下限|基準|目標|回数|頻度|間隔|時間|当番)$")
PLACE_HEAD = re.compile(r"(?:場所|会場|店|先|勤務地|拠点|パスワード|アドレス|URL|会議室|テーマ|議題|方法|名称|宛先|色|言語|形式)$")
SPENT = re.compile(r"だった|でした|かかっ|あった|見つか|使っ|払っ|覚え|申し込|集まっ|売れ|届い")

# Words that only name the kind of value, so "X の開始は13時" is a fact about X.
DEFAULT_ATTRIBUTE = {
    "time": {"時間", "営業", "営業時間", "受付", "受付時間", "開始", "開始時間", "開始時刻", "集合", "集合時間", "集合時刻", "時刻", "日時"},
    "when": {"日程", "日時", "日取り", "開催日", "日", "日付", "実施日", "曜日", "開催"},
    "person": {"担当", "担当者", "窓口"},
    "count": {"人数", "頻度", "回数"},
    "frequency": {"頻度", "間隔", "開催"},
}
SYNONYMS = [(re.compile(p), v) for p, v in (
    (r"(?:打ち合わせ|打合せ|打合わせ|打ち合せ|ミーティング|MTG|mtg)$", "会議"), (r"(?:締め切り|締切り|〆切|締切日|期日|締め日)$", "締切"),
    (r"納入日$", "納品日"), (r"^(?:会場|開催場所|開催地|置き場所|置き場|保管場所|保管先|保存先)$", "場所"), (r"(?<=..)開始$", ""), (r"^保管$", "場所"), (r"^担当者$", "担当"), (r"^値段$", "価格"))]
STATES = [("必要", "不要"), ("無料", "有料"), ("可能", "不可能"), ("可", "不可"), ("あり", "なし"), ("必須", "任意"),
          ("禁止", "許可"), ("公開", "非公開"), ("参加", "不参加"), ("オンライン", "対面")]

WEEKDAY = "月火水木金土日"
NUM = r"\d[\d,]*(?:\.\d+)?"
VALUE = re.compile("|".join((
    r"(?P<rate>(?:(?<!\d)1日|週|月|年)に?\d{1,3}(?:回|本|日|件|冊)(?!目))",
    r"(?P<phone>\d{2,4}-\d{2,4}-\d{3,4})",
    r"(?P<ymd>(?:(?P<year>\d{4})[年/-])?(?P<month>\d{1,2})(?:月|/)(?P<day>\d{1,2}日?|末|上旬|中旬|下旬)(?!\d))",
    r"(?P<relday>(?P<relmonth>今月|来月|再来月|翌月)の?(?P<rday>\d{1,2}日|末))",
    r"(?P<monthonly>(?<!\d)\d{1,2}月(?!曜))",
    r"(?P<relweek>(?P<rweek>今週|来週|再来週)の?(?P<rwd>[月火水木金土日])曜日?)",
    r"(?P<near>明日|明後日)",
    r"(?P<weekday>(?:(?<![一-龥])|(?<=第\d))(?:毎週|隔週)?の?(?P<wd>[月火水木金土日])曜日?)",
    r"(?P<time>(?P<half>午前|午後|朝|夜)?の?(?P<hour>\d{1,2})(?:時(?!間)(?:(?P<minute>\d{1,2})分|(?P<halfhour>半))?|:(?P<colon>\d{2})))",
    r"(?P<money>(?:" + NUM + r"億)?(?:" + NUM + r"万)?(?:" + NUM + r"千)?(?:" + NUM + r")?円)",
    r"(?P<dayonly>(?<![\d泊])\d{1,2}日(?!間|目))",
    r"(?P<count>(?P<cnum>" + NUM + r")(?P<unit>名|人|社|台|件|個|枚|冊|本|班|年|[かヶケカ]月|週間|日間|時間|分|%|点|回|キロ|kg|GB)(?!目))",
    r"(?P<frequency>毎日|毎週|隔週|毎月|隔月|四半期ごと)",
    r"(?P<person>(?<![一-龥ァ-ヴー])[一-龥々ァ-ヴーA-Za-z]{1,8}(?:さん|様|氏)(?!の))",
    r"(?P<number>(?<![\d.:A-Za-z-])\d{3,}(?![\d,.:/時月日年円-]))")))
# What may follow a value for the note to be stating it ("水曜日。", "水曜日に変更").
_MOVED = r"(?:変|延|緩|なっ|なり|なる|拡|縮|前倒|後ろ倒|引き|短|早)"
STATED = re.compile(
    r"(?:以上|以下|以内)?(?:(?:の?開始|の?集合|スタート|締め?切り?|分|の?予定|頃|ごろ)?(?:$|[、。:(]|です|だ(?!っ)|と(?:の|な|する|し|[^、。]{0,10}(?:聞|言|あっ|書|連絡|通知))|発|着(?!手)|で(?:す|いい|よい|お願|閉|終|開|行|、|変|[^、。]{0,12}(?:合意|承認|確定|決))"
    r"|に(?:$|、|決|確|定|変|代|替|な|する|し[たま]|延|ず|前倒|開(?:く|催)|行[うな]|実施|予定|引き|増|減|上が|下が|遅|交|切|改|移|戻|拡|短|緩|取り直|動|送|お願|早|繰|振)"
    r"|へ(?:$|変|と|延|ず|前倒|後ろ|切|移|繰|改|振|交|引)|から(?!の)|まで(?:$|、|です|と|に" + _MOVED + r")|(?:が|を)(?:担当|務|引き継|後任)|に(?:担当|任)))")

BOUNDARY = re.compile(r"については|について|に関して|の件|では|には|は|が(?![りるっれ])|を|も|、|:|$")
TIME_WORD = re.compile(
    r"^(?:(?:今|来|先|翌|本|再来)(?:日付?|月|週|年度?|期|後|回)|明日|昨日|次回|今度|最新|現在|新しい|例|午前|午後|朝|昼|夜|夕方|訂正|変更|連絡|日付|\d{1,2}月(?=から|より))"
    r"(?:から|に|で|の|より)?")
LEAD_IN = re.compile(r"^.*(?=[「『])|^.*[ぁ-ん]て(?=[一-龥ァ-ヴA-Z])")  # "相談して青葉商事" is about 青葉商事
SPLIT_PARTS = re.compile(r"(?:と|へ|から|で)?の|から")


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip()


def _canonical(term: str) -> str:
    for pattern, value in SYNONYMS:
        term = pattern.sub(value, term)
    return term


@dataclass(frozen=True)
class Fact:
    record: str
    day: date
    number: int          # position within its note
    kind: str
    value: str           # as written in the note
    key: tuple           # comparable form
    head: str            # what the value is about: "会議", "納期"
    qualifiers: frozenset[str]  # whose, or which one: "青葉商事"
    text: str
    mode: str            # plain, decided, change, proposal
    exclusive: bool      # two plain values cannot both be right
    previous: tuple | None = None  # the replaced value, when the note names it
    previous_value: str = ""

    @property
    def id(self) -> str:
        return f"fact/{RULES}/{self.record.removeprefix('record/')}/{self.number:02d}"

    @property
    def subject(self) -> str:
        return "の".join([*sorted(self.qualifiers), self.head])


# --- values ----------------------------------------------------------------

def _amount(text: str) -> float:
    total, rest = 0.0, text.rstrip("円").replace(",", "")
    for unit, scale in (("億", 1e8), ("万", 1e4), ("千", 1e3)):
        if unit in rest:
            head, rest = rest.split(unit, 1)
            total += float(head) * scale
    return total + (float(rest) if rest else 0.0)


def _month(day: date, ahead: int) -> tuple[int, int]:
    index = day.year * 12 + day.month - 1 + ahead
    return index // 12, index % 12 + 1


def _full(year: int, month: int, day: int) -> tuple | None:
    try:
        value = date(year, month, day)
    except ValueError:
        return None
    return (("month", month), ("day", str(day)), ("weekday", WEEKDAY[value.weekday()]), ("date", value.isoformat()))


def _when(match: re.Match[str], day: date) -> tuple | None:
    g = match.groupdict()
    if g["ymd"]:
        month, number = int(g["month"]), g["day"].rstrip("日")
        if not 1 <= month <= 12:
            return None
        if not number.isdigit():
            return (("month", month), ("day", number))
        if g["year"]:
            return _full(int(g["year"]), month, int(number))
        # No year: the closest one, looking up to four months back.
        year = day.year + (1 if day.month - month > 4 else -1 if month - day.month > 7 else 0)
        return _full(year, month, int(number))
    if g["relday"]:
        year, month = _month(day, {"今月": 0, "来月": 1, "翌月": 1, "再来月": 2}[g["relmonth"]])
        number = g["rday"].rstrip("日")
        return _full(year, month, int(number)) if number.isdigit() else (("month", month), ("day", number))
    if g["monthonly"]:
        month = int(g["monthonly"].rstrip("月"))
        return (("month", month),) if 1 <= month <= 12 else None
    if g["relweek"]:
        monday = day - timedelta(days=day.weekday())
        value = monday + timedelta(weeks={"今週": 0, "来週": 1, "再来週": 2}[g["rweek"]], days=WEEKDAY.index(g["rwd"]))
        return _full(value.year, value.month, value.day)
    if g["near"]:
        value = day + timedelta(days=1 if g["near"] == "明日" else 2)
        return _full(value.year, value.month, value.day)
    if g["weekday"]:
        return (("weekday", g["wd"]),)
    return (("day", g["dayonly"].rstrip("日")),)


def _value(match: re.Match[str], day: date) -> tuple[str, tuple] | None:
    g = match.groupdict()
    if g["rate"]:
        return "rate", (match[0].replace("に", ""),)
    if g["phone"] or g["number"]:
        return "number", (match[0],)
    if g["time"]:
        hour, minute = int(g["hour"]), int(g["minute"] or g["colon"] or (30 if g["halfhour"] else 0))
        if hour > 24 or minute > 59:
            return None
        if g["half"] in ("午後", "夜") and hour < 12:
            hour += 12
        return "time", (hour * 60 + minute, bool(g["half"]) or hour > 12)
    if g["money"]:
        return ("money", (_amount(match[0]),)) if len(match[0]) > 1 else None
    if g["count"]:
        unit = {"名": "人", "ヶ月": "か月", "ケ月": "か月", "カ月": "か月", "kg": "キロ"}.get(g["unit"], g["unit"])
        return "count:" + unit, (float(g["cnum"].replace(",", "")),)
    if g["frequency"]:
        return "frequency", (match[0],)
    if g["person"]:
        return "person", (re.sub(r"(?:さん|様|氏)$", "", match[0]),)
    key = _when(match, day)
    return ("when", key) if key else None


def _same(kind: str, a: tuple, b: tuple) -> bool:
    """True when both can hold at once: equal, or one only more precise."""
    if kind == "when":
        left, right = dict(a), dict(b)
        shared = left.keys() & right.keys()
        return bool(shared) and all(left[k] == right[k] for k in shared)
    if kind == "time":
        return a[0] == b[0] or (abs(a[0] - b[0]) == 720 and not (a[1] and b[1]))
    if kind == "text":
        return a[0] in b[0] or b[0] in a[0]
    return a == b


# --- reading one note ------------------------------------------------------

@dataclass
class _Topic:
    parts: list[str]
    marker: str
    start: int
    end: int


def _topics(sentence: str) -> list[_Topic]:
    topics, start = [], 0
    for match in BOUNDARY.finditer(sentence):
        phrase, begin = sentence[start:match.start()], start
        start = match.end()
        while TIME_WORD.match(phrase):
            phrase = TIME_WORD.sub("", phrase, count=1)
        parts = [_canonical(LEAD_IN.sub("", p).strip("「」『』\"' ()・")) for p in SPLIT_PARTS.split(phrase)]
        parts = [p for p in parts if p and not re.fullmatch(r"[ぁ-ん]{1,2}", p) and not TIME_WORD.fullmatch(p)]
        if parts and len(phrase) <= 40:
            topics.append(_Topic(parts, match[0], begin, match.end()))
    return topics


def _known(head: str) -> bool:
    return any(p.search(head) for p in (ROLE, DEADLINE, NUMBER_HEAD, AMOUNT_HEAD, PLACE_HEAD))


def _subject(topics: list[_Topic], start: int, end: int, carried: _Topic | None) -> _Topic | None:
    """The topic a value belongs to: before it, else after it, else from the last sentence."""
    before = [t for t in topics if t.end <= start and not VALUE.fullmatch(t.parts[-1])]
    marked = [t for t in before if t.marker in ("は", "が", "を", "については", "について", "の件", "では", "も")]
    for group in ([t for t in marked if _known(t.parts[-1])], [t for t in marked if t.marker == "は"], marked, before):
        if group:
            return group[-1]
    after = [t for t in topics if t.start >= end and t.marker in ("を", "は", "が")]
    return after[0] if after else carried


def _about(topic: _Topic, kind: str) -> tuple[str, frozenset[str]] | None:
    parts = list(topic.parts)
    default = DEFAULT_ATTRIBUTE.get(kind.split(":")[0], set())
    if len(parts) > 1 and parts[-1] in default:
        parts.pop()
    head = parts[-1]
    if re.search(r"(?:さん|様|氏)$", head) or CHANGE.search(head) or re.fullmatch(r"[\d年月日/]+", head):
        return None  # people do many things on many days
    return head, frozenset(parts[:-1])


def _succeeds(topic: _Topic, topics: list[_Topic]) -> _Topic:
    """"責任者が交代し、後任は松本さん" is about 責任者, not about a post called 後任."""
    if topic.parts[-1] != "後任":
        return topic
    posts = [t for t in topics if t.end <= topic.start and t.parts[-1] != "後任" and ROLE.search(t.parts[-1])]
    return posts[-1] if posts else topic


def read_facts(record: str, day: str, text: str) -> list[Fact]:
    """Facts stated in one note, in order."""
    text, noted, facts, carried = _nfkc(text), date.fromisoformat(day), [], None
    sentences = [s for s in re.split(r"[。!\n]+", text) if s.strip()]
    for place, sentence in enumerate(sentences):
        sentence = sentence.strip()
        if len(sentence) > LONGEST_SENTENCE:
            continue
        following = sentences[place + 1] if place + 1 < len(sentences) else ""
        if PROPOSAL.search(sentence) or re.search(r"見送|断った|やめることに|しないこと", following):
            mode = "proposal"
        elif CHANGE.search(sentence) or FROM_NOW.match(sentence):
            mode = "change"
        else:
            mode = "decided" if DECIDED.search(sentence) else "plain"
        topics = _topics(sentence)

        def add(kind: str, value: str, key: tuple, topic: _Topic | None, exclusive: bool,
                previous: tuple | None = None, previous_value: str = "") -> None:
            about = _about(topic, kind) if topic else None
            if about:
                facts.append(Fact(record, noted, len(facts), kind, value, key, *about, text, mode,
                                  exclusive, previous, previous_value))

        found = []
        for match in VALUE.finditer(sentence):
            parsed = _value(match, noted)
            if parsed:
                found.append((match, *parsed))
        for n, (match, kind, key) in enumerate(found):
            tail, topic = sentence[match.end():], _subject(topics, match.start(), match.end(), carried)
            neighbours = [f for f in found[max(0, n - 1):n + 2] if f[0] is not match and f[1] == kind]
            if any(sentence[min(match.end(), o[0].end()):max(match.start(), o[0].start())] in ("と", "、", "か", "または")
                   for o in neighbours):
                continue  # "火曜と木曜": several values at once
            later = next((f for f in found[n + 1:] if f[1] == kind), None)
            if re.match(r"(?:ではなく|じゃなく|でなく|をやめ|→)", tail) or (
                    mode == "change" and later and re.match(r"から|より", tail)
                    and not sentence[later[0].end():].startswith("まで")):
                continue  # the value being replaced; read below as `previous`
            earlier = found[n - 1] if n and found[n - 1][1] == kind else None
            previous, previous_value = None, ""
            if earlier and re.match(r"(?:から|より|ではなく|じゃなく|でなく|をやめ|→)", sentence[earlier[0].end():]) and (
                    mode == "change" and not tail.startswith("まで")):
                previous, previous_value = earlier[2], earlier[0][0]
            moves = mode in ("change", "decided") and re.match(r"[^、。]{0,8}(?:に|へ|まで)[^、。]{0,6}", tail)
            moves = moves and (CHANGE.search(moves[0]) or DECIDED.search(tail[:moves.end() + 3]))
            stated = STATED.match(tail) or moves or re.match(r"の(?:午前|午後|夕方|夜|朝|昼|放課後)?(?:$|、|です|に[^、。]{0,4}(?:行|する|集|開))", tail) or kind == "rate" or (n + 1 < len(found) and re.fullmatch(r"の?\(?", sentence[match.end():found[n + 1][0].start()]))
            if not stated or not topic or mode in ("plain", "decided") and SPENT.search(tail[:12]) and not tail.startswith("と"):
                continue
            topic = _succeeds(topic, topics)
            head = topic.parts[-1]
            if kind == "person" and not (ROLE.search(head) or head.endswith("先") or previous or re.search(r"担当|引き継|後任|務め", sentence)):
                continue
            if kind == "number" and not NUMBER_HEAD.search(head):
                continue
            if kind == "time" and re.match(r"まで|で(?:閉|終)", tail) or kind == "when" and tail.startswith("まで") and "から" in sentence[:match.start()]:
                kind += ":end"
            nth = re.search(r"第(\d)$", sentence[:match.start()])
            if match["weekday"] and nth:
                key += (("nth", nth[1]),)
            exclusive = topic.marker == "は" and bool(
                kind.startswith(("when", "time", "number", "frequency", "rate")) or kind == "person" and (ROLE.search(head) or head.endswith("先"))
                or AMOUNT_HEAD.search(head))
            add(kind, match[0], key, topic, exclusive, previous, previous_value)
            if match["weekday"] and match[0][:2] in ("毎週", "隔週"):
                add("frequency", match[0][:2], (match[0][:2],), topic, exclusive)

        for positive, negative in STATES:
            match = re.search(rf"(?:^|(?<=[、。はがを]))([^、。はがを]*?)(は|が|を)?({negative}|{positive})(?=$|、|です|だ(?!っ)|に(?:変|な|す|し|切)|とな|との)", sentence)
            if match and (match[1] or match[2]):
                topic = _subject([t for t in topics if t.marker == "は"], match.start(), match.end(), None)
                # "駐車場は予約が必要" and "駐車場の予約は必要" say the same.
                inner = match[1].strip("「」 ")
                parts = [*topic.parts, inner] if topic and topic.parts[-1] != inner else [inner] if not topic else topic.parts
                own = [t for t in topics if t.end == match.start(3)]
                if own and (not topic or own[0] is topic):
                    parts = own[0].parts
                if parts[-1]:
                    add("state:" + positive, match[3], (match[3],), _Topic(parts, "は", 0, 0), True)
                break
        _read_words(sentence, mode, found, topics, carried, add)
        cancelled = CANCEL.search(sentence)
        if cancelled and mode != "proposal":
            topic = _subject(topics, cancelled.start(), cancelled.end(), carried)
            if topic and topic.start < cancelled.start():
                add("cancel", cancelled[1], (cancelled[1],), topic, True)
        named = [t for t in topics if t.marker in ("は", "が", "を", "の件", "については", "について")
                 and not re.search(r"(?:さん|様|氏)$", t.parts[-1])]
        carried = named[0] if named else carried
    return facts


def _read_words(sentence: str, mode: str, found: list, topics: list[_Topic], carried: _Topic | None, add: Any) -> None:
    """Values that are plain words, such as a place or a department."""
    spans = [(m.start(), m.end()) for m, _, _ in found]
    moved = re.search(r"([一-龥ァ-ヴーA-Za-z]{1,8})さん(?:は|が|の勤務地は).*?([一-龥ァ-ヴー]{2,10}?)(?:オフィス|支店|支社|営業所)(?:へ|に|の|勤務)", sentence)
    if moved and re.search(r"異動|所属|勤務|転勤|配属", sentence):
        add("text", moved[2], (moved[2],), _Topic([moved[1] + "さん", "勤務地"], "は", 0, 0), True)
        return
    word = r"([^、。はがを]{1,24}?)"
    kept = re.search(word + r"に(?:置[いくき]|保管|保存|しまっ)(?!場)", sentence)
    if kept and not VALUE.search(kept[1]):
        topic = _subject(topics, kept.start(1), kept.end(1), None)
        if topic:
            parts = [*(topic.parts[:-1] if topic.parts[-1] in ("場所", "保管") else topic.parts), "場所"]
            add("text", kept[1], (kept[1],), _Topic(parts, "は", 0, 0), topic.marker == "は")
        return
    swap = re.search(r"(?:は|が|を|、)" + word + r"(?:から|ではなく|じゃなく|でなく)" + word + r"(?:に|へ|です|だ|で|$)", sentence)
    if swap and mode == "change":
        value, previous, at = swap[2], swap[1], swap.start(1)
    else:
        stated = re.search(r"(?:は|が|を|、)(?:(?:今|来|本)[日月週年後](?:から|より)?、?)?" + word +
                           r"(?:$|です|だ(?!っ)|とのこと|に(?:$|決|確定|変|な[っりる]|する|した|しま|切り替|移|改め)|へ(?:変|移|切)|とな[っりる]|で(?:行[うな]|実施|開[くい催]|や[るっ]))", sentence)
        # A comma may stand between the topic and the value, as in "会場が変わり、別館になった".
        options = [stated] if stated else []
        while options and options[-1][0].startswith("、") is False and "、" in sentence[options[-1].end():]:
            more = re.compile(r"、" + word + r"(?:です|だ(?!っ)|に(?:決|確定|変|な[っりる]|する|した)|とな[っりる])").search(sentence, options[-1].end() - 1)
            if not more:
                break
            options.append(more)
        if not options:
            return
        stated = options[-1]
        value, previous, at = stated[1], "", stated.start(1)
    if any(start < at + len(value) and at < end for start, end in spans):
        return
    topic = _subject(topics, at, at + len(value), carried)
    if not topic:
        return
    if re.search(r"[いくたてるう]$|(?:もの|こと|ため|よう|そう|ところ|まま|中|済み)$", value) or not re.search(r"[一-龥ァ-ヴーA-Za-z\d]", value) or CHANGE.search(value):
        return  # a description, not a name
    add("text", value, (value,), topic, topic.marker in ("は", "が") and bool(PLACE_HEAD.search(topic.parts[-1])), (previous,) if previous else None, previous)


# --- comparing two notes ---------------------------------------------------

@lru_cache(maxsize=None)
def _surroundings(fact: Fact) -> tuple[set[str], set[str]]:
    """Names (quoted, or numbered like 顧客12) and other nouns that a note gives besides the fact itself."""
    rest = fact.text
    for known in (fact.value, fact.previous_value, fact.head):
        rest = rest.replace(known, " ") if known else rest
    names = set(re.findall(r"[「『](.+?)[」』]", rest)) | set(re.findall(r"[一-龥々ァ-ヴーA-Za-z]{2,}\d+", rest))
    words = {w for w in re.findall(r"[一-龥々ァ-ヴーA-Za-z]{3,}", VALUE.sub(" ", rest)) if not CHANGE.search(w)}
    return names, words


def _mentions(text: str, name: str) -> bool:
    """`name` occurs in full: 顧客1 is not mentioned by 顧客12."""
    at = text.find(name)
    while at >= 0:
        around = text[at - 1:at] + name[0], name[-1] + text[at + len(name):at + len(name) + 1]
        if not any(re.fullmatch(r"\d\d|[A-Za-z][A-Za-z]", pair) for pair in around):
            return True
        at = text.find(name, at + 1)
    return False


def _about_same(old: Fact, new: Fact) -> bool:
    """Whether two facts are about the same thing. A vaguer mention ("会議" for "営業会議") is not enough."""
    named = all(_mentions(new.text, q) for q in old.qualifiers)
    if old.head != new.head:
        # "AではなくB", in a note that names the thing without naming the attribute.
        return bool(new.previous and old.qualifiers and named and _same(old.kind, old.key, new.previous))
    if not named or not all(_mentions(old.text, q) for q in new.qualifiers):
        return False
    (old_names, old_words), (new_names, new_words) = _surroundings(old), _surroundings(new)
    if not (old_names <= new_names or new_names <= old_names):
        return False  # "案件1" and "案件2", even when both also mention "社員3"
    if not old.qualifiers and not new.qualifiers and _known(old.head) and not old_names & new_names:
        # "責任者は佐藤さん" does not say whose; each note naming something else means two things.
        return not (old_words - new_words and new_words - old_words)
    return True


def _over(old: Fact, new: Fact, grace: int) -> bool:
    """The old date had already passed: the new note is about the next occurrence."""
    value = dict(old.key).get("date") if old.kind.startswith("when") else None
    return bool(value) and not DEADLINE.search(old.head) and date.fromisoformat(value) + timedelta(days=grace) < new.day


def compare(old: Fact, new: Fact) -> str | None:
    """UPDATE, CONFLICT or None for two facts; `new` is the later note."""
    if "proposal" in (old.mode, new.mode) or old.record == new.record:
        return None
    if new.kind == "cancel" and old.kind != "cancel":
        described = old.kind.startswith(("when", "time", "frequency", "text", "count", "person"))
        described = described and not CANCEL.search(old.text)
        return UPDATE if described and _about_same(old, new) and not _over(old, new, 0) else None
    if old.kind != new.kind or _same(old.kind, old.key, new.key) or not _about_same(old, new):
        return None
    cited = new.previous is not None and _same(old.kind, old.key, new.previous)
    if old.day != new.day or new.mode == "change" and old.mode != "change":
        if new.mode == "change":
            return UPDATE if cited or not _over(old, new, 7) else None
        if new.mode == "decided":
            return UPDATE if not _over(old, new, 0) else None
    if not (old.exclusive and new.exclusive) or _over(old, new, 0):
        return None
    if old.kind == "when" and not dict(old.key).keys() & dict(new.key).keys():
        return None  # "4月" and "月曜日" may both be right
    return CONFLICT


def asks_about(question: str, fact: Fact) -> bool:
    """Whether a question names what a fact is about, and not merely the same attribute.

    "契約期間は?" is not about 保証期間, and キャッチコピー is not about キャンプ.
    """
    question = _nfkc(question)
    kinds = (ROLE, DEADLINE, NUMBER_HEAD, AMOUNT_HEAD, PLACE_HEAD, re.compile("会議$"))
    own, before = fact.head, None
    while own != before:  # 電話番号 -> 電話 -> nothing
        before = own
        for kind in kinds:
            own = kind.sub("", own)
    names = [name for name in (own, *fact.qualifiers) if len(name) > 1]
    if not names:
        return _mentions(question, fact.head)
    for name in names:
        name = re.sub(r"(?:さん|様|氏)$", "", name)
        if name in question:
            return True
        # Part of a name is enough when it is a word: two kanji, or three other letters.
        parts = {name[n:n + size] for size in (2, 3) for n in range(len(name) - size + 1)}
        if any(part in question for part in parts
               if re.fullmatch(r"[一-龥々]{2}|[ァ-ヴーA-Za-z\d]{3}", part)):
            return True
    return False


@dataclass(frozen=True)
class Change:
    kind: str
    old: Fact
    new: Fact

    def describe(self) -> str:
        if self.kind == UPDATE:
            return (f"{self.old.subject}: 「{self.old.value}」（{self.old.day}）から"
                    f"「{self.new.value}」（{self.new.day}）に変わりました。")
        return (f"{self.old.subject}: 「{self.old.value}」（{self.old.day}）と"
                f"「{self.new.value}」（{self.new.day}）が食い違っています。どちらが正しいか分かりません。")


def _order(fact: Fact) -> tuple:
    # On one day the order is unknown, unless one of the two speaks of a change.
    return fact.day, fact.mode == "change", fact.record, fact.number


class _Earlier:
    """Facts seen so far, found by what they are about, so that a new fact meets only likely partners."""

    def __init__(self) -> None:
        self._subjects: dict[tuple, list[Fact]] = defaultdict(list)     # (kind, head, qualifiers)
        self._qualified: dict[str, dict[tuple, None]] = defaultdict(dict)  # a qualifier -> its subjects
        self._unqualified: dict[tuple, dict[str, list[Fact]]] = defaultdict(lambda: defaultdict(list))
        self._kinds: dict[str, None] = {}
        self._longest = 0

    def add(self, fact: Fact) -> None:
        self._kinds[fact.kind] = None
        subject = (fact.kind, fact.head, fact.qualifiers)
        for qualifier in fact.qualifiers:
            self._qualified[qualifier][subject] = None
            self._longest = max(self._longest, len(qualifier))
        if fact.qualifiers:
            self._subjects[subject].append(fact)
            return
        # Without qualifiers, the names and character pairs of the note tell whose fact it may be.
        names = _surroundings(fact)[0]
        self._subjects[(*subject, frozenset(names))].append(fact)
        pairs = self._unqualified[fact.kind, fact.head]
        for pair in {fact.text[n:n + 2] for n in range(len(fact.text) - 1)}:
            pairs[pair].append(fact)
        for name in names:
            self._qualified["\0" + name][(*subject, frozenset(names))] = None

    def partners(self, fact: Fact, mentioned: list[str]) -> list[list[Fact]]:
        """Lists of earlier facts, oldest first; each list is about one subject."""
        kinds = [k for k in self._kinds if k != "cancel"] if fact.kind == "cancel" else [fact.kind]
        subjects: dict[tuple, None] = {}
        for qualifier in mentioned:
            for subject in self._qualified[qualifier]:
                if subject[0] in kinds and (subject[1] == fact.head or fact.previous) and subject[2] <= set(mentioned):
                    subjects[subject] = None
        lists = []
        for kind in kinds:
            if fact.qualifiers:
                pairs = self._unqualified.get((kind, fact.head), {})
                keys = [q[n:n + 2] for q in fact.qualifiers for n in range(len(q) - 1)]
                if keys:
                    lists.append(min((pairs.get(key, []) for key in keys), key=len))
                continue
            names = _surroundings(fact)[0]
            subjects[kind, fact.head, frozenset(), frozenset()] = None
            for name in names:
                for subject in self._qualified.get("\0" + name, ()):
                    if subject[:2] == (kind, fact.head) and (subject[3] <= names or names <= subject[3]):
                        subjects[subject] = None
            if not names:  # a note that names nothing may be about any of them
                lists.append(self._unqualified.get((kind, fact.head), {}).get(fact.head[:2], []))
        return lists + [self._subjects[s] for s in subjects if s in self._subjects]

    def mentioned(self, text: str) -> list[str]:
        """Known qualifiers that occur in a note."""
        parts = {text[n:n + size] for n in range(len(text)) for size in range(1, min(self._longest, 40, len(text) - n) + 1)}
        return sorted(q for q in parts if q in self._qualified and _mentions(text, q))


def _settles(old: Fact, new: Fact) -> bool:
    """Whatever came before `old` was already compared with it, so `new` need not look further back."""
    if (old.kind, old.head, old.qualifiers) != (new.kind, new.head, new.qualifiers):
        return False
    return bool(old.qualifiers) or _surroundings(old) == _surroundings(new)


class ChangeLog:
    """Changes and conflicts among notes, whatever order they are added in.

    A value is linked to the ones it directly follows, not to its whole past, so
    the work and the result grow with the number of notes, not with its square.
    """

    def __init__(self) -> None:
        self.facts: dict[str, list[Fact]] = {}
        self._links: list[Change] | None = None
        self._latest: dict[Fact, Fact] = {}
        self._replaced: dict[Fact, list[Fact]] = {}
        self._disputes: dict[str, list[Change]] = {}

    def add(self, record: str, day: str, text: str) -> None:
        if record not in self.facts:
            self.facts[record] = read_facts(record, day, text)
            if self.facts[record]:
                self._links = None

    @property
    def changes(self) -> list[Change]:
        if self._links is None:
            self._link()
        return self._links or []

    def _link(self) -> None:
        links, earlier, newer = [], _Earlier(), defaultdict(list)
        facts = sorted((f for found in self.facts.values() for f in found if f.mode != "proposal"), key=_order)
        text, mentioned = None, []
        for new in facts:
            if new.text != text:
                text, mentioned = new.text, earlier.mentioned(new.text)
            seen, settled = set(), False
            for candidates in earlier.partners(new, mentioned):
                for old in candidates[:-LOOK_BACK - 1:-1]:
                    if old.id in seen or settled and _settles(old, new):
                        continue
                    seen.add(old.id)
                    kind = compare(old, new)
                    if kind:
                        links.append(Change(kind, old, new))
                        if kind == UPDATE:
                            newer[old].append(new)
                    agrees = old.kind == new.kind and _same(old.kind, old.key, new.key)
                    if (kind or agrees) and _settles(old, new) and (new.mode == "plain" or old.mode == "change"):
                        settled = True
            earlier.add(new)
        self._links, self._latest, self._replaced, self._disputes = links, {}, defaultdict(list), defaultdict(list)
        for fact in reversed(facts):  # newest first: what replaced a fact is already resolved
            if fact in newer:
                following = max(newer[fact], key=_order)
                self._latest[fact] = self._latest.get(following, following)
        for fact in facts:
            if fact in self._latest:
                self._replaced[self._latest[fact]].append(fact)
        for change in self.open_conflicts():
            self._disputes[change.old.record].append(change)
            self._disputes[change.new.record].append(change)

    def replaced_by(self, fact: Fact) -> Fact | None:
        """The fact that holds now, when `fact` no longer does."""
        return self._latest.get(fact) if self.changes else None

    def open_conflicts(self) -> list[Change]:
        """Conflicts that no later note has settled."""
        return [c for c in self.changes if c.kind == CONFLICT and c.old not in self._latest and c.new not in self._latest]

    def about(self, record: str) -> list[Change]:
        """What a reader of this note must know: values since replaced, and open conflicts."""
        replaced = [(fact, self.replaced_by(fact)) for fact in self.facts.get(record, [])]
        return [Change(UPDATE, fact, latest) for fact, latest in replaced if latest] + self._disputes.get(record, [])

    def earlier(self, record: str) -> list[tuple[Fact, list[Fact]]]:
        """This note's values that still hold, each with the values it replaced, oldest first."""
        if not self.changes:
            return []
        return [(fact, self._replaced[fact]) for fact in self.facts.get(record, []) if fact in self._replaced]

    def is_proposal(self, record: str) -> bool:
        """The note only talks about an undecided or dropped plan."""
        facts = self.facts.get(record, [])
        return bool(facts) and all(f.mode == "proposal" for f in facts)


# --- keeping the result in the Core ----------------------------------------

def save_changes(core: SemanticCoreBridge, log: ChangeLog) -> int:
    """Record facts as CLAIMs and their links in the Core. Returns how many items were new.

    Each CLAIM references its note. A replaced CLAIM becomes SUPERSEDED, and a
    conflict is a CONTRADICTS relation, open while both sides are ACTIVE.
    Everything here can be rebuilt from the notes, so the next call completes
    an interrupted one.
    """
    prefix = f"fact/{RULES}/"
    status = {item["id"]: item["claim_status"]
              for item in ContextRetriever(core).search_all(prefix, kinds=["CLAIM"])["items"]
              if item["id"].startswith(prefix)}
    against: dict[Fact, list[Change]] = defaultdict(list)
    for change in log.changes:
        if change.kind == CONFLICT:
            against[change.old].append(change)
            against[change.new].append(change)
    facts = sorted({f for change in log.changes for f in (change.old, change.new)}, key=lambda f: (f.day, f.id))
    present, groups = set(status), []
    for fact in facts:
        if fact.id in present:
            continue
        present.add(fact.id)
        # A conflict is committed together with whichever of its claims comes last.
        groups.append(([{"id": fact.id, "kind": "CLAIM", "references": [fact.record], "content": json.dumps(
            {"subject": fact.subject, "value": fact.value, "date": fact.day.isoformat()}, ensure_ascii=False)}], [
            {"id": f"{c.new.id}/contradicts/{c.old.id}", "kind": "CONTRADICTS", "from": c.new.id, "to": c.old.id}
            for c in against[fact] if {c.old.id, c.new.id} <= present]))
    for fact in facts:
        latest = log.replaced_by(fact)
        if latest and status.get(fact.id, "ACTIVE") == "ACTIVE":
            groups.append(([], [{"id": f"{fact.id}/superseded", "kind": "SUPERSEDES", "from": latest.id, "to": fact.id}]))
    for start in range(0, len(groups), COMMIT_GROUPS):
        batch = groups[start:start + COMMIT_GROUPS]
        nodes, relations = [n for g in batch for n in g[0]], [r for g in batch for r in g[1]]
        name = "changes/" + hashlib.sha256("".join(i["id"] for i in nodes + relations).encode()).hexdigest()[:24]
        core.apply_semantic_delta({"delta_id": "delta/" + name, "idempotency_key": "idem/" + name,
                                   "expected_state_version": core.state_version, "nodes": nodes, "relations": relations})
    return sum(len(nodes) + len(relations) for nodes, relations in groups)
