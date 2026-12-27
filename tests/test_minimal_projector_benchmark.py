import unittest

from pathlib import Path

from tools.benchmark_cpu_projectors import (
    CASES, MAX_TOKENS, build_command, make_prompt, projection_schema, validate_projection,
)


class MinimalProjectorBenchmarkTests(unittest.TestCase):
    def test_prompt_is_compact_and_contains_only_inventory_and_input(self):
        prompt = make_prompt("qwen3", CASES[0])
        self.assertIn('"information": "柴犬"', prompt)
        self.assertIn('"id": "cluster-dog"', prompt)
        self.assertIn('"id": "cluster-cat"', prompt)
        self.assertNotIn("evidence_spans", prompt)
        self.assertNotIn("attributes", prompt)
        self.assertNotIn("relations", prompt)

    def test_generation_budget_is_small(self):
        self.assertLessEqual(MAX_TOKENS, 128)

    def test_command_is_noninteractive_constrained_and_memory_bounded(self):
        command = build_command(Path("model.gguf"), "qwen3", CASES[0])
        self.assertTrue(command[2].endswith("llama-completion"))
        self.assertIn("--no-conversation", command)
        self.assertIn("--json-schema", command)
        self.assertEqual(command[command.index("-c") + 1], "2048")

    def test_reasoning_is_closed_only_for_qwen3(self):
        self.assertTrue(make_prompt("qwen3", CASES[0]).endswith("</think>\n\n"))
        self.assertNotIn("<think>", make_prompt("chatml", CASES[0]))

    def test_schema_offers_every_candidate_and_no_candidate(self):
        schema = projection_schema(CASES[0])
        self.assertEqual(schema["properties"]["target_cluster"]["enum"],
                         ["cluster-dog", "cluster-cat", None])

    def test_accepts_exact_minimal_projection(self):
        value = {"information": "柴犬", "target_cluster": "cluster-dog", "distance": 92}
        self.assertTrue(validate_projection(value, "柴犬", {"cluster-dog", "cluster-cat"}))

    def test_rejects_unknown_cluster_and_extra_semantics(self):
        unknown = {"information": "柴犬", "target_cluster": "cluster-unknown", "distance": 92}
        extra = {"information": "柴犬", "target_cluster": "cluster-dog", "distance": 92,
                 "attributes": []}
        self.assertFalse(validate_projection(unknown, "柴犬", {"cluster-dog", "cluster-cat"}))
        self.assertFalse(validate_projection(extra, "柴犬", {"cluster-dog", "cluster-cat"}))

    def test_rejects_invalid_distance(self):
        for distance in (-1, 101, True, 1.5):
            value = {"information": "柴犬", "target_cluster": "cluster-dog", "distance": distance}
            self.assertFalse(validate_projection(value, "柴犬", {"cluster-dog"}))

    def test_no_candidate_is_explicit_null(self):
        case = next(item for item in CASES if item["id"] == "no_candidate")
        value = {"information": case["information"], "target_cluster": None, "distance": 0}
        self.assertTrue(validate_projection(value, case["information"],
                                             {item["id"] for item in case["clusters"]}))


if __name__ == "__main__":
    unittest.main()
