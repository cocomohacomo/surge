import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

from benchmark_thought_loop import correct, mentions  # noqa: E402
from surge_adapter.semantic_core_bridge import SemanticCoreBridge  # noqa: E402
from surge_adapter.thought_loop import ThoughtLoop, total  # noqa: E402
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
    """Replays replies in order; a reply may be a function of the prompt."""

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def complete(self, system, user, schema, max_tokens):
        self.prompts.append(user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(user) if callable(reply) else reply


def plan(question, *keywords, mode="latest", done=False):
    return {"done": done, "question": question, "keywords": list(keywords) or ["x"], "mode": mode}


def read(**values):
    """Pick the values whose text appears on a numbered record line of the prompt."""
    def reply(user):
        findings = []
        for text in user.splitlines():
            number, _, rest = text.partition(". ")
            findings += [{"no": int(number), "value": v} for k, v in values.items()
                         if number.isdigit() and k in rest]
        return {"findings": findings}
    return reply


class ThoughtLoopTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = pathlib.Path(folder.name) / "memory.sgj"

    def open(self):
        core = SemanticCoreBridge(self.journal)
        self.addCleanup(core.close)
        return core, ThoughtMemory(core)

    def test_second_hop_uses_the_current_value(self):
        _, memory = self.open()
        self.assertEqual(memory.add_records(RECORDS), 5)
        self.assertEqual(memory.add_records(RECORDS), 0)
        model = ScriptedModel(
            plan("「倉庫」の責任者は誰か", "責任者"), read(佐藤さんに="佐藤さん", 引き継ぐ="鈴木さん"),
            plan("鈴木さんの内線番号", "内線"), read(鈴木さんの内線="2222"),
            plan("", done=True), {"found": True, "answer": "2222"})
        result = ThoughtLoop(model, memory).run("「倉庫」の責任者の内線は?")
        self.assertEqual((result["answer"], result["reused"]), ("2222", False))
        self.assertIn("佐藤さん（古い値）", model.prompts[2])
        self.assertIn("鈴木さん（現在の値）", model.prompts[2])
        steps = memory.steps(result["run"])
        self.assertEqual([f["current"] for f in memory.findings(steps[0]["id"])], [False, True])

    def test_interrupted_run_resumes_after_reopen_without_repeating_calls(self):
        core, memory = self.open()
        memory.add_records(RECORDS)
        broken = ScriptedModel(plan("「倉庫」の責任者は誰か", "責任者"),
                               read(佐藤さんに="佐藤さん", 引き継ぐ="鈴木さん"),
                               plan("鈴木さんの内線番号", "内線"), ConnectionError("power off"))
        with self.assertRaises(ConnectionError):
            ThoughtLoop(broken, memory).run("内線は?")
        core.close()

        core, memory = self.open()
        rest = ScriptedModel(read(鈴木さんの内線="2222"), plan("", done=True),
                             {"found": True, "answer": "2222"})
        self.assertEqual(ThoughtLoop(rest, memory).run("内線は?")["answer"], "2222")
        self.assertEqual(rest.replies, [])
        core.close()

        _, memory = self.open()
        again = ThoughtLoop(ScriptedModel(), memory).run("内線は?")
        self.assertTrue(again["reused"])
        memory.add_records([{"date": "2026-04-01", "text": "鈴木さんの内線番号は3333。"}])
        self.assertNotEqual(memory.run_id("内線は?"), again["run"])

    def test_invented_values_are_dropped_and_nothing_found_needs_no_answer_call(self):
        _, memory = self.open()
        memory.add_records(RECORDS)
        model = ScriptedModel(plan("佐藤さんの内線番号", "内線"), read(佐藤さんの内線="9999"),
                              plan("", done=True))
        self.assertFalse(ThoughtLoop(model, memory).run("佐藤さんの内線は?")["found"])

    def test_all_mode_reads_past_one_batch_and_tallies_in_code(self):
        _, memory = self.open()
        memory.add_records([{"date": f"2026-05-{d:02d}", "text": f"佐藤さんが出張。交通費{d}00円。"}
                            for d in range(1, 13)])
        def amounts(user):
            return {"findings": [{"no": int(t.split(".")[0]), "value": t.split("交通費")[1].rstrip("。")}
                                 for t in user.splitlines() if "交通費" in t and t[0].isdigit()]}
        model = ScriptedModel(plan("佐藤さんの交通費", "出張", mode="all"), amounts, amounts,
                              plan("", done=True), {"found": True, "answer": "7800円"})
        ThoughtLoop(model, memory).run("合計は?")
        self.assertIn("件数: 12件、合計: 7800円", model.prompts[-1])

    def test_total_refuses_mixed_or_ambiguous_values(self):
        self.assertEqual(total(["12,000円", "交通費500円"]), "12500円")
        self.assertEqual(total(["1.5万円", "5千円"]), "20000円")
        self.assertIsNone(total(["3件", "500円"]))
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
