#include "surge/cognitive_bias.hpp"
#include "test_support.hpp"
#include <cmath>
#include <limits>

int main() {
  using namespace surge;
  CognitiveBiasInput input;
  input.has_target_cluster = true;
  input.distance = 100.0;
  input.metric = {CognitiveBiasMetricDirection::SimilarityHigherIsCloser, 0.0, 100.0};
  input.signals = {0.2, 0.1, 0.0, 0.1, 0.0};
  input.signals.known_mask = AllCognitiveBiasSignalsKnown;
  const auto association = CognitiveBiasEngine::evaluate(input);
  CHECK(association.accepted);
  CHECK(association.classification == CognitiveBiasClass::Association);
  CHECK(std::abs(association.association_affinity - 1.0) < 1e-12);
  CHECK(association.membership_weight > 0.0 && association.membership_weight <= 1.0);

  input.metric.direction = CognitiveBiasMetricDirection::DistanceLowerIsCloser;
  input.distance = 0.0;
  const auto lower_distance = CognitiveBiasEngine::evaluate(input);
  CHECK(lower_distance.accepted);
  CHECK(std::abs(lower_distance.association_affinity - 1.0) < 1e-12);

  input.metric.direction = CognitiveBiasMetricDirection::DistanceLowerIsCloser;
  input.distance = 100.0; // Zero association affinity isolates Focus.
  input.signals = {1.0, 0.0, 0.0, 0.0, 0.0};
  input.signals.known_mask = AllCognitiveBiasSignalsKnown;
  const auto focused = CognitiveBiasEngine::evaluate(input);
  CHECK(focused.accepted);
  CHECK(focused.classification == CognitiveBiasClass::Focus);

  input.has_target_cluster = false;
  input.distance.reset();
  input.signals = {0.0, 0.0, 0.0, 1.0, 0.0};
  input.signals.known_mask = AllCognitiveBiasSignalsKnown;
  const auto novel = CognitiveBiasEngine::evaluate(input);
  CHECK(novel.accepted);
  CHECK(novel.classification == CognitiveBiasClass::Novelty);
  CHECK(novel.association_affinity == 0.0);

  input.distance = 0.0;
  CHECK(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_DISTANCE_WITHOUT_TARGET");
  input.distance.reset();
  input.signals.known_mask = FocusAlignmentKnown;
  input.signals.focus_alignment = std::numeric_limits<double>::quiet_NaN();
  CHECK(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_SIGNAL_OUT_OF_RANGE");

  input.signals = {};
  input.has_target_cluster = true;
  input.distance = std::numeric_limits<double>::infinity();
  CHECK(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_DISTANCE_PROFILE_INVALID");

  CognitiveBiasPolicy invalid_policy;
  invalid_policy.focus_weight = -1.0;
  input.distance = 1.0;
  CHECK(CognitiveBiasEngine::evaluate(input, invalid_policy).error ==
      "COGNITIVE_BIAS_POLICY_WEIGHT_INVALID");

  // UNKNOWN is not treated as an observed zero. Only the known novelty axis
  // participates, and its weight is normalized against itself.
  input.has_target_cluster = false;
  input.distance.reset();
  input.signals = {};
  input.signals.known_mask = NoveltyKnown;
  input.signals.novelty = 0.8;
  input.signals.focus_alignment = std::numeric_limits<double>::quiet_NaN();
  const auto partial = CognitiveBiasEngine::evaluate(input);
  CHECK(partial.accepted);
  CHECK(partial.classification == CognitiveBiasClass::Novelty);
  CHECK(std::abs(partial.membership_weight - 0.8) < 1e-12);
  CHECK(partial.observed_signal_mask == NoveltyKnown);

  // All axes UNKNOWN must defer to Unresolved, not silently imply no bias.
  input.signals = {};
  input.signals.known_mask = 0;
  const auto unknown = CognitiveBiasEngine::evaluate(input);
  CHECK(unknown.accepted);
  CHECK(unknown.classification == CognitiveBiasClass::Unresolved);
  CHECK(unknown.membership_weight == 0.0);
  CHECK(unknown.observed_signal_mask == 0);

  // Target association is still available independently of unknown internal signals.
  // Lower is closer, so 0.0 is the nearest and 1.0 the farthest distance.
  input.has_target_cluster = true;
  input.distance = 0.0;
  input.metric = {CognitiveBiasMetricDirection::DistanceLowerIsCloser, 0.0, 1.0};
  const auto target_only = CognitiveBiasEngine::evaluate(input);
  CHECK(target_only.accepted);
  CHECK(target_only.classification == CognitiveBiasClass::Association);
  CHECK(std::abs(target_only.membership_weight - 1.0) < 1e-12);

  input.distance = 1.0;
  const auto farthest = CognitiveBiasEngine::evaluate(input);
  CHECK(farthest.accepted);
  CHECK(farthest.classification == CognitiveBiasClass::Unresolved);
  CHECK(farthest.membership_weight == 0.0);

  input.signals.known_mask = 0x80;
  CHECK(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_SIGNAL_MASK_INVALID");
  return 0;
}
