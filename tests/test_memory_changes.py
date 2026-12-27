import contextlib
import io
import itertools
import json
import pathlib
import random
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from evaluate_memory_changes import evaluate, load, related_notes  # noqa: E402
from surge_adapter.context_retrieval import ContextRetriever  # noqa: E402
from surge_adapter.long_term_memory import LongTermMemory  # noqa: E402
from surge_adapter.memory_changes import CONFLICT, UPDATE, ChangeLog, asks_about, compare, read_facts, save_changes  # noqa: E402
from surge_adapter.memory_cli import main  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402

MEETING = [{"date": "2026-01-05", "text": "営業会議は火曜日の10時から。"},
           {"date": "2026-01-20", "text": "営業会議は水曜日に変更になった。"},
           {"date": "2026-02-10", "text": "営業会議を木曜日に変更した。"}]
PRICE = [{"date": "2026-01-05", "text": "新商品の価格は1,200円。"},
         {"date": "2026-01-09", "text": "新商品の価格は1,500円。"}]


def log_of(*notes):
    log = ChangeLog()
    for number, note in enumerate(notes):
        log.add(f"record/{note['date']}/{number}", note["date"], note["text"])
    return log


def summary(log):
    return sorted((c.kind, c.old.value, c.new.value) for c in log.changes)


class ChangeLogTest(unittest.TestCase):
    def test_only_the_changed_value_is_replaced(self):
        log = log_of(*MEETING)
        weekday, hour = log.facts["record/2026-01-05/0"]
        self.assertEqual(log.replaced_by(weekday).value, "木曜日")
        self.assertIsNone(log.replaced_by(hour))
        (current, earlier), = log.earlier("record/2026-02-10/2")
        self.assertEqual((current.value, [f.value for f in earlier]), ("木曜日", ["火曜日", "水曜日"]))

    def test_order_of_adding_does_not_matter(self):
        expected = None
        for order in itertools.permutations(MEETING + PRICE):
            result = summary(log_of(*order))
            expected = expected or result
            self.assertEqual(result, expected)

    def test_a_later_decision_settles_a_conflict(self):
        self.assertEqual([c.kind for c in log_of(*PRICE).open_conflicts()], [CONFLICT])
        settled = log_of(*PRICE, {"date": "2026-01-12", "text": "訂正: 新商品の価格は正しくは1,500円。"})
        self.assertEqual(settled.open_conflicts(), [])

    def test_plans_are_marked_and_replace_nothing(self):
        log = log_of(MEETING[0], {"date": "2026-01-20", "text": "営業会議を金曜日にする案が出たが、見送りになった。"})
        self.assertEqual(log.changes, [])
        self.assertTrue(log.is_proposal("record/2026-01-20/1"))

    def test_next_occurrence_is_not_a_change(self):
        self.assertEqual(log_of({"date": "2026-01-05", "text": "定例会は1月12日。"},
                                {"date": "2026-02-05", "text": "定例会は2月9日。"}).changes, [])

    def test_change_and_original_on_one_day(self):
        notes = [{"date": "2026-01-05", "text": t} for t in ("朝会は9時から。", "朝会を9時半に変更した。")]
        for order in (notes, notes[::-1]):
            self.assertEqual(summary(log_of(*order)), [(UPDATE, "9時", "9時半")])

    def test_work_grows_with_the_number_of_notes(self):
        forms = ("営業会議は{d}日。", "営業会議を{d}日に変更した。", "案件{i}番の担当は社員{i}さんで、期限は3月{d}日です。",
                 "品川支店の点検の打ち合わせは3月{d}日の{h}時から。", "「案{i}」を開始。責任者は社員{i}さん。")
        for form in forms:
            log = log_of(*({"date": f"2026-01-{i % 28 + 1:02d}", "text": form.format(i=i, d=i % 27 + 1, h=i % 9 + 9)}
                           for i in range(1000)))
            with mock.patch("surge_adapter.memory_changes.compare", side_effect=compare) as calls:
                self.assertLess(len(log.changes), 5000, form)
            self.assertLess(calls.call_count, 200_000, form)

    def test_long_text_without_punctuation_is_quick(self):
        started = time.process_time()
        log_of({"date": "2026-01-05", "text": "abcdefg" * 3000}, {"date": "2026-01-05", "text": "変更は必要" * 3000})
        self.assertLess(time.process_time() - started, 5)

    def test_odd_input_is_read_without_error(self):
        for text in ("", "。", "は", "13月45日に変更", "25時61分から", "円に変更", "2026年2月30日に延期", "「」の「", "→" * 50, "はがを" * 200):
            log_of({"date": "2026-01-05", "text": text}, {"date": "2026-01-06", "text": text})


class StoredChangesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = pathlib.Path(folder.name) / "memory.journal"

    def claims(self, core):
        return {json.loads(i["content"])["value"]: i["claim_status"]
                for i in ContextRetriever(core).search_all("fact/", kinds=["CLAIM"])["items"]}

    def test_core_agrees_after_restarts_and_late_notes(self):
        for note in (MEETING[2], MEETING[0], *PRICE, MEETING[1]):
            with SemanticCoreBridge(self.store) as core:
                LongTermMemory(core).add_records([note])
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            self.assertEqual(self.claims(core), {"火曜日": "SUPERSEDED", "水曜日": "SUPERSEDED", "木曜日": "ACTIVE",
                                                 "1,200円": "ACTIVE", "1,500円": "ACTIVE"})
            version = core.state_version
            self.assertEqual(save_changes(core, memory.changes), 0)
            self.assertEqual(core.state_version, version)

    def test_more_changes_than_one_core_transaction(self):
        notes = [n for i in range(150) for n in (
            {"date": "2026-01-05", "text": f"第{i}班の定員は40名。"}, {"date": "2026-01-06", "text": f"第{i}班の定員は50名。"},
            {"date": "2026-01-05", "text": f"案件{i}の納期は4月1日。"}, {"date": "2026-01-06", "text": f"案件{i}の納期を5月1日に変更。"})]
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            memory.add_records(notes)
            self.assertEqual(len(memory.changes.changes), 300)
            self.assertEqual(save_changes(core, memory.changes), 0)

    def test_found_notes_bring_the_current_value(self):
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            memory.add_records(MEETING + PRICE)
            old = next({"id": k, **v} for k, v in memory.records.items() if v["text"] == MEETING[0]["text"])
            first, latest = memory.with_changes([old])
            self.assertIn("「火曜日」は古い情報。2026-02-10に「木曜日」へ変わった", first["text"])
            self.assertIn("「木曜日」の前は「火曜日」（2026-01-05）、「水曜日」（2026-01-20）", latest["text"])
            price = next({"id": k, **v} for k, v in memory.records.items() if "1,200円" in v["text"])
            self.assertEqual(["未確認" in n["text"] for n in memory.with_changes([price])], [True, True])

    def test_other_topics_do_not_grow_the_prompt(self):
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            memory.add_records([*MEETING, *PRICE, {"date": "2026-01-01", "text": "経費精算の締め日は毎月25日。"}])
            notes = {v["text"]: {"id": k, **v} for k, v in memory.records.items()}
            found = [notes[t] for t in ("経費精算の締め日は毎月25日。", PRICE[1]["text"], MEETING[0]["text"])]
            shown = memory.with_changes(found, "経費の申請はいつまで?")
            self.assertEqual([n["id"] for n in shown], [n["id"] for n in found])
            self.assertEqual([("食い違い" in n["text"], "古い情報" in n["text"]) for n in shown],
                             [(False, False), (False, False), (False, True)])
            self.assertEqual(len(memory.with_changes(found, "新商品の価格は?")), 4)
            asked = memory.with_changes([notes[MEETING[0]["text"]], found[0]], "営業の定例は前は何曜日だった?")
            self.assertIn("の前は「火曜日」", asked[-1]["text"])

    def test_a_question_must_name_the_subject(self):
        for question, text, expected in (
                ("青葉商事との契約期間は何年？", "保証期間は3年です。", False),
                ("キャッチコピーは何案？", "キャンプの集合は朝7時。", False),
                ("田中さんの電話番号は？", "サポート窓口の電話番号は03-1234-5678。", False),
                ("開発会議はいつ？", "営業会議は火曜日。", False),
                ("サポートの電話番号は？", "サポート窓口の電話番号は03-1234-5678。", True),
                ("営業の定例は前は何曜日だった？", "営業会議は火曜日。", True),
                ("予算はいくら？", "予算は80万円。", True),
                ("田中さんの内線は？", "田中さんの内線番号は2314。", True)):
            facts = read_facts("record/x", "2026-01-05", text)
            self.assertTrue(facts, text)
            self.assertEqual(any(asks_about(question, f) for f in facts), expected, question)

    def test_disputes_are_told_only_when_relevant(self):
        with SemanticCoreBridge(self.store) as core:
            memory = LongTermMemory(core)
            memory.add_records(MEETING + PRICE)
            notes = {v["text"]: {"id": k, **v} for k, v in memory.records.items()}
            meeting, price = notes[MEETING[2]["text"]], notes[PRICE[1]["text"]]
            self.assertEqual(len(memory.disputes([price, meeting], "")), 1)
            self.assertEqual(len(memory.disputes([meeting, price], "1,500円です")), 1)
            self.assertEqual(memory.disputes([meeting, price], "木曜日"), [])

    def test_commands_report_changes(self):
        def command(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["--store", str(self.store), *args]), 0)
            return out.getvalue()
        self.assertNotIn("変わりました", command("add", MEETING[0]["text"], "--date", MEETING[0]["date"]))
        self.assertIn("「火曜日」（2026-01-05）から「水曜日」（2026-01-20）に変わりました",
                      command("add", MEETING[1]["text"], "--date", MEETING[1]["date"]))
        self.assertNotIn("変わりました", command("add", PRICE[0]["text"], "--date", PRICE[0]["date"]))
        self.assertIn("食い違っています", command("add", PRICE[1]["text"], "--date", PRICE[1]["date"]))
        self.assertEqual(command("changes").count("\n"), 2)
        self.assertEqual(command("changes", "営業").count("\n"), 1)
        self.assertIn("見つかりませんでした", command("changes", "存在しない"))


class ChangeFixtureTest(unittest.TestCase):
    def test_no_false_alarm_and_no_regression(self):
        result = evaluate(load())
        self.assertEqual(result["false_alarms"], [])
        self.assertLessEqual(len(result["missed"]), 9)

    def test_projects_that_share_people_are_not_mixed_up(self):
        log = log_of(*({"date": "2026-01-05", "text": f"案件{i}番の担当は社員{i % 7}さんで、期限は3月{i % 28 + 1}日です。"}
                       for i in range(300)))
        self.assertEqual(log.changes, [])

    def test_many_customers_are_never_mixed_up(self):
        rng, log = random.Random(0), ChangeLog()
        for number in range(3000):
            note = rng.choice(load())[rng.choice(("old", "new"))]
            log.add(f"record/{number:05d}", note["date"], f"顧客{rng.randint(1, 400)}の{note['text']}")
        self.assertGreater(len(log.changes), 10)
        for change in log.changes:
            self.assertEqual(change.old.text.split("の")[0], change.new.text.split("の")[0], change.describe())

    def test_unrelated_notes_report_nothing(self):
        self.assertEqual(related_notes(), [])


if __name__ == "__main__":
    unittest.main()
