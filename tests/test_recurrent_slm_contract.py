import unittest

from surge_adapter.recurrent_slm_contract import (
    CognitiveFeedback,
    CognitiveProjection,
    MODEL_CANDIDATES,
    RecurrentConfig,
    should_halt,
)


class RecurrentSlmContractTests(unittest.TestCase):
    def test_model_matrix_has_separate_roles(self):
        self.assertEqual(
            [item.role for item in MODEL_CANDIDATES],
            ["primary-recurrent-research", "japanese-cpu-comparison", "small-kernel-baseline"],
        )

    def test_depth_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "RECURRENT_DEPTH_RANGE_INVALID"):
            RecurrentConfig(max_depth=17)

    def test_projection_requires_finite_values_and_provenance(self):
        with self.assertRaisesRegex(ValueError, "PROJECTION_NONFINITE"):
            CognitiveProjection((float("nan"),), "digest", "model", 1)
        with self.assertRaisesRegex(ValueError, "PROJECTION_PROVENANCE_MISSING"):
            CognitiveProjection((0.1,), "", "model", 1)

    def test_feedback_is_versioned_and_finite(self):
        self.assertEqual(CognitiveFeedback(3, (0.1,)).state_version, 3)
        with self.assertRaisesRegex(ValueError, "FEEDBACK_NONFINITE"):
            CognitiveFeedback(3, (float("inf"),))

    def test_halt_requires_stability_and_verifier_by_default(self):
        config = RecurrentConfig()
        self.assertFalse(should_halt(
            config=config, depth=4, stable_steps=1, delta=0.0001, verifier_passed=True
        ))
        self.assertFalse(should_halt(
            config=config, depth=4, stable_steps=2, delta=0.0001, verifier_passed=False
        ))
        self.assertTrue(should_halt(
            config=config, depth=4, stable_steps=2, delta=0.0001, verifier_passed=True
        ))

    def test_max_depth_is_hard_stop(self):
        config = RecurrentConfig(max_depth=6, initial_depth=4)
        self.assertTrue(should_halt(
            config=config, depth=6, stable_steps=0, delta=10.0, verifier_passed=False
        ))


if __name__ == "__main__":
    unittest.main()
