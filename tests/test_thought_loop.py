import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from benchmark_thought_loop import correct, mentions  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import (  # noqa: E402
    ANSWER, CONFIRM, FORMS, HAPPENED, KIND, READ, REPHRASE, ThoughtLoop, one_side, total)
from surge_adapter.thought_memory import ThoughtMemory  # noqa: E402
from thought_loop_corpus import build  # noqa: E402

RECORDS = [
    {"date": "2026-01-10", "text": "「倉庫」の責任者は佐藤さんに決まった。"},
    {"date": "2026-02-01", "text": "佐藤さんの内線番号は1111。"},
    {"date": "2026-02-02", "text": "鈴木さんの内線番号は2222。"},
    {"date": "2026-03-10", "text": "「倉庫」の責任者は今日から鈴木さんが引き継ぐ。"},
    {"date": "2026-03-11", "text": "駅前の定食屋で昼食。"},
]


class ScriptedModel:
    """Answers each kind of call; reading is a lookup from cues in the prompt to a value."""

    def __init__(self, about="倉庫", pick="最新", through=(), wanted="責任者",
                 cues=None, wording=None, fail_after=None, form="ほか", other=()):
        self.kind = {"path": [about, *through, wanted], "form": form, "pick": pick}
        self.other = list(other)
        self.cues, self.wording, self.fail_after = cues or {}, wording, fail_after
        self.prompts = {prompt.rule: [] for prompt in (KIND, READ, HAPPENED, ANSWER, REPHRASE, CONFIRM)}

    def seen(self, prompt):
        return self.prompts[prompt.rule]

    def complete(self, prompt, user):
        if self.fail_after is not None and len(self.seen(READ)) >= self.fail_after:
            raise ConnectionError("power off")
        self.seen(prompt).append(user)
        if prompt is KIND:
            return self.kind
        if prompt is REPHRASE:
            return {"words": self.other}
        if prompt is ANSWER:
            return {"answer": self.wording}
        miss = "なし" if prompt is READ else "いいえ"
        return {"answer": next((v for cue, v in self.cues.items() if all(c in user for c in cue.split("|"))), miss)}


LEAD = {"責任者は佐藤さん": "佐藤さん", "引き継ぐ": "鈴木さん"}
PHONE = {"佐藤さんの内線番号は1": "1111", "鈴木さんの内線番号は2": "2222"}
HOP = {"through": ["責任者"], "wanted": "内線番号",
       "cues": {**{"責任者は誰|" + cue: v for cue, v in LEAD.items()}, **PHONE}}


class ThoughtLoopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = pathlib.Path(folder.name) / "memory.sgj"

    def open(self, extra=()):
        core = SemanticCoreBridge(self.journal)
        self.addCleanup(core.close)
        memory = ThoughtMemory(core)
        memory.add_records(RECORDS + list(extra))
        return core, memory

    def test_who_fixed_something_is_not_who_is_in_charge(self):
        _, memory = self.open([{"date": "2026-04-01", "text": "「倉庫」の不具合を田中さんが直した。"},
                               {"date": "2026-03-20", "text": "「倉庫」は今日から山本さんが見る。"}])
        cues = {"内容|今日から山本さん": "はい", "内容|": "いいえ", **LEAD, "直した": "田中さん", "見る": "山本さん"}
        model = ScriptedModel(cues=cues)
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者は?")["answer"], "山本さん")
        self.assertEqual(len(model.seen(CONFIRM)), 2)

    def test_the_old_side_of_a_change_is_turned_into_the_new_one(self):
        text = "納期を9月27日から12月8日に変更。"
        self.assertEqual(one_side("最新", "9月27日", text), "12月8日")
        self.assertEqual(one_side("最初", "12月8日", text), "9月27日")
        self.assertEqual(one_side("最新", "12月8日", text), "12月8日")
        self.assertEqual(one_side("最新", "10時", "会議は10時から12時まで。"), "10時")
        self.assertEqual(one_side("最新", "1,200万円", "予算は1,200万円から900万円に。"), "900万円")

    def test_the_first_value_is_asked_for_in_many_words(self):
        _, memory = self.open()
        for words, path in (("初めに決めた「倉庫」の責任者は?", {}),
                            ("「倉庫」の責任者、スタート時点では誰の予定でしたか?",
                             {"through": ["責任者"], "wanted": "予定"})):
            result = ThoughtLoop(ScriptedModel(cues=LEAD, **path), memory).run(words)
            self.assertEqual(result["answer"], "佐藤さん", words)

    def test_a_record_of_a_change_needs_no_check(self):
        _, memory = self.open([{"date": "2026-04-01", "text": "「倉庫」、佐藤さんから田中さんへ。"}])
        model = ScriptedModel(cues={"佐藤さんから": "田中さん", **LEAD})
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者は?")["answer"], "田中さん")
        self.assertEqual(model.seen(CONFIRM), [])

    def test_a_date_is_not_a_company_or_a_place(self):
        for value, fits in (("9月12日", False), ("3万円", False), ("5025", False), ("青葉商事", True), ("3号館", True), ("四日市", True)):
            self.assertEqual(bool(FORMS["会社"].fullmatch(value)), fits, value)
            self.assertEqual(bool(FORMS["場所"].fullmatch(value)), fits, value)

    def test_second_hop_uses_the_current_value(self):
        _, memory = self.open()
        self.assertEqual(memory.add_records(RECORDS), 0)
        result = ThoughtLoop(ScriptedModel(**HOP), memory).run("「倉庫」の責任者の内線は?")
        self.assertEqual((result["answer"], result["reused"]), ("2222", False))
        steps = memory.steps(result["run"])
        self.assertEqual(steps[1]["ask"], "鈴木さんの内線番号は何ですか?")
        self.assertEqual([(f["value"], f["current"]) for f in memory.findings(steps[0]["id"])],
                         [("佐藤さん", False), ("鈴木さん", True)])

    def test_first_value_ignores_later_changes(self):
        _, memory = self.open()
        result = ThoughtLoop(ScriptedModel(pick="最初", cues=LEAD), memory).run("最初の責任者は?")
        self.assertEqual(result["answer"], "佐藤さん")

    def test_records_are_not_asked_whether_a_value_was_the_first(self):
        _, memory = self.open()
        model = ScriptedModel(pick="最初", wanted="当初の責任者", cues=LEAD)
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」は当初だれが責任者でしたか?")["answer"], "佐藤さん")
        self.assertTrue(all("質問: 「倉庫」の責任者は何ですか?" in p for p in model.seen(READ)))

    def test_interrupted_run_resumes_after_reopen_without_repeating_finished_steps(self):
        core, memory = self.open()
        with self.assertRaises(ConnectionError):  # fails while reading for the second step
            ThoughtLoop(ScriptedModel(**HOP, fail_after=2), memory).run("倉庫の責任者の内線は?")
        core.close()

        core, memory = self.open()
        rest = ScriptedModel(**HOP)
        self.assertEqual(ThoughtLoop(rest, memory).run("倉庫の責任者の内線は?")["answer"], "2222")
        self.assertEqual(rest.seen(KIND), [])
        self.assertTrue(all("鈴木さんの内線番号は何ですか?" in p for p in rest.seen(READ)))
        core.close()

        _, memory = self.open()
        again = ThoughtLoop(ScriptedModel(fail_after=0), memory).run("倉庫の責任者の内線は?")
        self.assertTrue(again["reused"])
        memory.add_records([{"date": "2026-04-01", "text": "鈴木さんの内線番号は3333。"}])
        self.assertNotEqual(memory.run_id("倉庫の責任者の内線は?"), again["run"])

    def test_invented_values_are_dropped(self):
        _, memory = self.open()
        model = ScriptedModel(about="佐藤さん", cues={"内線番号は1111": "9999"})
        self.assertFalse(ThoughtLoop(model, memory).run("佐藤さんの内線は?")["found"])

    def test_the_name_asked_about_is_not_an_answer(self):
        _, memory = self.open()
        model = ScriptedModel(**{**HOP, "cues": {**HOP["cues"], "鈴木さんの内線番号は何|引き継ぐ": "鈴木さん"}})
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者の内線は?")["answer"], "2222")

    def test_a_value_of_the_wrong_form_is_dropped(self):
        _, memory = self.open()
        cues = {"番号は何|引き継ぐ": "「倉庫」の責任者", **HOP["cues"]}
        model = ScriptedModel(**{**HOP, "cues": cues, "form": "番号"})
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者の内線は?")["answer"], "2222")
        for form, good, bad in (("日時", "8月2日", "佐藤さん"), ("金額", "1,200万円", "8月2日"),
                                ("番号", "2222", "8月2日"), ("場所", "大阪", "佐藤さん"), ("人", "佐藤さん", "2222")):
            self.assertTrue(FORMS[form].fullmatch(good))
            self.assertFalse(FORMS[form].fullmatch(bad))

    def test_a_found_record_leads_to_others_worded_like_it(self):
        noise = [{"date": f"2026-04-{d:02d}", "text": f"「倉庫」の締め切りを{d}回目の会議でも聞かれた。"} for d in range(1, 16)]
        dues = [{"date": "2026-02-02", "text": "「倉庫」の納期を8月2日に決定。締め切りは結局いつかという話。"},
                {"date": "2026-06-01", "text": "「倉庫」の納期を9月1日に決定。"}]
        _, memory = self.open(noise + dues)
        model = ScriptedModel(cues={"8月2日に": "8月2日", "9月1日に": "9月1日"})
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の締め切りは結局いつ?")["answer"], "9月1日")
        self.assertLessEqual(len(model.seen(READ)), 12)

    def test_words_of_the_question_are_not_an_answer_unless_it_offers_a_choice(self):
        _, memory = self.open()
        for question, expected in (("「倉庫」の責任者の内線は?", "2222"), ("担当は佐藤さんと鈴木さんのどちら?", "鈴木さん")):
            model = ScriptedModel(**{**HOP, "cues": {**HOP["cues"], "番号は何|引き継ぐ": "責任者"}})
            if "どちら" in question:
                model = ScriptedModel(cues=LEAD)
            self.assertEqual(ThoughtLoop(model, memory).run(question)["answer"], expected)

    def test_the_quoted_name_starts_the_path(self):
        _, memory = self.open()
        model = ScriptedModel(about="交代後", through=["倉庫"], cues=LEAD)
        result = ThoughtLoop(model, memory).run("交代後の「倉庫」の責任者は?")
        self.assertEqual((result["answer"], len(memory.steps(result["run"]))), ("鈴木さん", 1))

    def test_records_naming_someone_else_are_not_read(self):
        _, memory = self.open()
        model = ScriptedModel(about="鈴木さん", cues=PHONE)
        self.assertEqual(ThoughtLoop(model, memory).run("鈴木さんの内線番号は何ですか?")["answer"], "2222")
        self.assertNotIn("1111", "".join(model.seen(READ)))

    def test_counting_and_adding_are_done_in_code(self):
        trips = [{"date": f"2026-05-{d:02d}", "text": f"佐藤さんが出張。交通費{d}00円。"} for d in range(1, 16)]
        _, memory = self.open(trips)
        amounts = {f"交通費{d}00円": f"{d}00円" for d in range(1, 16)}
        for pick, cues, expected in (("合計", amounts, "12000円"), ("件数", {"出張。": "はい"}, "15件")):
            model = ScriptedModel(about="佐藤さん", pick=pick, cues=cues)
            self.assertEqual(ThoughtLoop(model, memory).run(f"佐藤さんの出張の交通費は合計いくら? {pick}")["answer"], expected)

    def test_a_count_needs_a_question_about_quantity(self):
        _, memory = self.open()
        model = ScriptedModel(pick="件数", cues=LEAD)
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者は?")["answer"], "鈴木さん")

    def test_a_total_is_told_from_a_count_and_from_one_amount(self):
        trips = [{"date": f"2026-05-0{d}", "text": f"佐藤さんが出張。交通費{d}00円。"} for d in range(1, 4)]
        _, memory = self.open(trips)
        cues = {"何回|出張。": "はい", **{f"交通費{d}00円": f"{d}00円" for d in range(1, 4)}}
        for question, expected in (("佐藤さんは出張に何回行った?", "3件"), ("佐藤さんの直近の交通費はいくら?", "300円"),
                                   ("佐藤さんの交通費は合計いくら?", "600円")):
            model = ScriptedModel(about="佐藤さん", wanted="交通費", pick="合計", cues=cues)
            answer = ThoughtLoop(model, memory).run(question)["answer"]
            self.assertEqual(answer, expected)

    def test_a_list_needs_a_question_about_several_values(self):
        _, memory = self.open()
        model = ScriptedModel(**HOP, pick="一覧")
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者の内線番号は?")["answer"], "2222")

    def test_falls_back_to_the_question_when_the_detour_finds_nothing(self):
        _, memory = self.open()
        model = ScriptedModel(through=["責任者"], wanted="名前", cues={"責任者の名前は?|引き継ぐ": "鈴木さん"})
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者の名前は?")["answer"], "鈴木さん")

    def test_no_fallback_when_the_second_step_finds_nothing(self):
        _, memory = self.open()
        cues = {"責任者は誰|引き継ぐ": "鈴木さん", "責任者の住所は?|引き継ぐ": "鈴木さん"}
        model = ScriptedModel(through=["責任者"], wanted="住所", cues=cues)
        self.assertFalse(ThoughtLoop(model, memory).run("「倉庫」の責任者の住所は?")["found"])

    def test_a_role_left_out_of_the_plan_is_tried_when_nothing_was_found(self):
        _, memory = self.open()
        model = ScriptedModel(wanted="内線", form="番号", cues={**HOP["cues"]})
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者につながる内線は何番?")["answer"], "2222")
        self.assertEqual(model.seen(REPHRASE), [])

    def test_other_names_are_tried_when_nothing_was_found(self):
        _, memory = self.open()
        model = ScriptedModel(wanted="リーダー", cues={"責任者は何|引き継ぐ": "鈴木さん"}, other=["長", "責任者"])
        result = ThoughtLoop(model, memory).run("「倉庫」のリーダーは?")
        self.assertEqual(result["answer"], "鈴木さん")
        self.assertEqual(len(memory.steps(result["run"])), 3)

    def test_after_a_detour_other_names_are_asked_of_the_person_found(self):
        _, memory = self.open()
        model = ScriptedModel(through=["責任者"], wanted="電話", other=["内線番号"], cues=HOP["cues"], form="番号")
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者の電話は?")["answer"], "2222")

    def test_a_name_cut_into_pieces_is_put_together(self):
        _, memory = self.open([{"date": "2026-05-01", "text": "「倉庫改修」の納期は8月2日。"}])
        for about, through, wanted in (("倉庫", ["改修"], "納期"), ("倉庫", [], "改修")):
            model = ScriptedModel(about=about, through=through, wanted=wanted, cues={"8月2日": "8月2日"})
            result = ThoughtLoop(model, memory).run(f"「倉庫改修」はいつまで? {wanted}")
            self.assertEqual(result["answer"], "8月2日")
            self.assertEqual(memory.steps(result["run"])[0]["about"], "倉庫改修")

    def test_what_an_amount_is_called_is_not_a_step_of_its_own(self):
        _, memory = self.open([{"date": "2026-05-01", "text": "「合計表」の予算は300万円。"}])
        model = ScriptedModel(about="合計表", through=["予算"], wanted="直近の金額", pick="合計", form="金額",
                              cues={"300万円": "300万円"})
        result = ThoughtLoop(model, memory).run("「合計表」の予算、直近の金額はいくら?")
        self.assertEqual((result["answer"], len(memory.steps(result["run"]))), ("300万円", 1))

    def test_a_count_is_checked_again_when_the_plain_word_disagrees(self):
        faults = [{"date": "2026-05-01", "text": "「倉庫」で不具合。画面が出ない。"},
                  {"date": "2026-05-02", "text": "「倉庫」の画面案を見た。"}]
        _, memory = self.open(faults)
        cues = {"何回|画面案": "はい", "何件ありましたか|画面が出ない": "はい"}
        model = ScriptedModel(pick="件数", wanted="不具合の回数", cues=cues)
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の不具合は何回?")["answer"], "1件")

    def test_open_ended_list_is_worded_by_the_model(self):
        _, memory = self.open()
        model = ScriptedModel(pick="一覧", cues=LEAD, wording="佐藤さんから鈴木さんに交代")
        self.assertEqual(ThoughtLoop(model, memory).run("「倉庫」の責任者の経緯は?")["answer"], model.wording)
        self.assertIn("→ 佐藤さん\n- [2026-03-10]", model.seen(ANSWER)[0])

    def test_a_copied_change_keeps_the_side_that_was_asked_for(self):
        self.assertEqual(one_side("最新", "8月2日から9月1日"), "9月1日")
        self.assertEqual(one_side("最初", "8月2日ではなく9月1日"), "8月2日")
        self.assertEqual(one_side("最新", "南町書店から3冊"), "南町書店から3冊")

    def test_total_refuses_mixed_or_ambiguous_values(self):
        self.assertEqual(total(["12,000円", "交通費500円"]), "12500円")
        self.assertEqual(total(["1.5万円", "5千円"]), "20000円")
        self.assertIsNone(total(["3件", "500円"]))
        self.assertEqual(total(["交通費は5,900円だった。", "100"]), "6000円")
        self.assertIsNone(total(["1月2日"]))
        self.assertIsNone(total([]))


class ScoringTests(unittest.TestCase):
    def test_numbers_match_whole_values_only(self):
        self.assertTrue(mentions("合計は73,300円です", "73300"))
        self.assertFalse(mentions("12月1日", "2月1日"))
        self.assertFalse(mentions("13件", "3"))

    def test_stale_value_or_false_claim_is_wrong(self):
        case = {"accept": ["8月2日"], "forbid": ["7月1日"]}
        self.assertTrue(correct(case, {"found": True, "answer": "8月2日です"}))
        self.assertFalse(correct(case, {"found": True, "answer": "7月1日から8月2日に変更"}))
        self.assertFalse(correct({"accept": None, "forbid": []}, {"found": True, "answer": "1234"}))

    def test_splits_share_no_names_and_are_reproducible(self):
        records, cases = build("test", 1)
        self.assertEqual((records, cases), build("test", 1))
        text = "".join(r["text"] for r in records)
        self.assertNotIn("在庫管理刷新", text)
        for case in cases:
            for value in case["accept"] or []:
                if case["kind"] not in ("count", "sum"):
                    self.assertIn(value, text)


if __name__ == "__main__":
    unittest.main()
