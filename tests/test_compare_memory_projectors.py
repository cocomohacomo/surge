import unittest
from collections import Counter

from tools.compare_memory_projectors import (
    best_threshold, evaluate, lexical_rows, load_corpus, mcnemar_p, request_body, wilson,
)


class CompareMemoryProjectorsTests(unittest.TestCase):
    def setUp(self):
        self.corpus = load_corpus()

    def test_corpus_is_balanced_and_unique(self):
        cases = self.corpus["cases"]
        self.assertEqual(len({c["information"] for c in cases}), 120)
        counts = Counter(c["expected_target"] for c in cases)
        self.assertEqual(counts.pop(None), 24)
        self.assertEqual(counts, {c["id"]: 8 for c in self.corpus["clusters"]})
        members = {m for c in self.corpus["clusters"] for m in c["members"]}
        self.assertFalse(members & {c["information"] for c in cases})

    def test_perfect_and_constant_answers(self):
        rows = [{"id": c["id"], "prediction": c["expected_target"]} for c in self.corpus["cases"]]
        self.assertEqual(evaluate({"method": "x", "rows": rows}, self.corpus)[0]["correct"], 120)
        rows = [{"id": c["id"], "prediction": None} for c in self.corpus["cases"]]
        self.assertEqual(evaluate({"method": "x", "rows": rows}, self.corpus)[0]["correct"], 24)

    def test_missing_case_is_rejected(self):
        with self.assertRaises(ValueError):
            evaluate({"method": "x", "rows": lexical_rows(self.corpus)[1:]}, self.corpus)

    def test_threshold_separates_no_candidate(self):
        rows = [{"id": "a", "scores": {"x": 0.9}}, {"id": "b", "scores": {"x": 0.2}}]
        cut = best_threshold(rows, {"a": "x", "b": None})
        self.assertTrue(0.2 < cut < 0.9)

    def test_statistics(self):
        self.assertEqual(wilson(50, 100), [0.404, 0.596])
        self.assertEqual(mcnemar_p([True] * 5, [False] * 5), 0.0625)
        self.assertEqual(mcnemar_p([True], [True]), 1.0)

    def test_answer_is_not_leaked_to_the_model(self):
        case = self.corpus["cases"][0]
        changed = {**case, "expected_target": "other", "kind": "other", "id": "other"}
        self.assertEqual(request_body(self.corpus, case), request_body(self.corpus, changed))


if __name__ == "__main__":
    unittest.main()
