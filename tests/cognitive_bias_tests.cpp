#include "surge/cognitive_bias.hpp"
#include <cassert>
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
  assert(association.accepted);
  assert(association.classification == CognitiveBiasClass::Association);
  assert(std::abs(association.association_affinity - 1.0) < 1e-12);
  assert(association.membership_weight > 0.0 && association.membership_weight <= 1.0);

  input.metric.direction = CognitiveBiasMetricDirection::DistanceLowerIsCloser;
  input.distance = 0.0;
  const auto lower_distance = CognitiveBiasEngine::evaluate(input);
  assert(lower_distance.accepted);
  assert(std::abs(lower_distance.association_affinity - 1.0) < 1e-12);

  input.metric.direction = CognitiveBiasMetricDirection::DistanceLowerIsCloser;
  input.distance = 100.0; // Zero association affinity isolates Focus.
  input.signals = {1.0, 0.0, 0.0, 0.0, 0.0};
  input.signals.known_mask = AllCognitiveBiasSignalsKnown;
  const auto focused = CognitiveBiasEngine::evaluate(input);
  assert(focused.accepted);
  assert(focused.classification == CognitiveBiasClass::Focus);

  input.has_target_cluster = false;
  input.distance.reset();
  input.signals = {0.0, 0.0, 0.0, 1.0, 0.0};
  input.signals.known_mask = AllCognitiveBiasSignalsKnown;
  const auto novel = CognitiveBiasEngine::evaluate(input);
  assert(novel.accepted);
  assert(novel.classification == CognitiveBiasClass::Novelty);
  assert(novel.association_affinity == 0.0);

  input.distance = 0.0;
  assert(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_DISTANCE_WITHOUT_TARGET");
  input.distance.reset();
  input.signals.known_mask = FocusAlignmentKnown;
  input.signals.focus_alignment = std::numeric_limits<double>::quiet_NaN();
  assert(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_SIGNAL_OUT_OF_RANGE");

  input.signals = {};
  input.has_target_cluster = true;
  input.distance = std::numeric_limits<double>::infinity();
  assert(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_DISTANCE_PROFILE_INVALID");

  CognitiveBiasPolicy invalid_policy;
  invalid_policy.focus_weight = -1.0;
  input.distance = 1.0;
  assert(CognitiveBiasEngine::evaluate(input, invalid_policy).error ==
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
  assert(partial.accepted);
  assert(partial.classification == CognitiveBiasClass::Novelty);
  assert(std::abs(partial.membership_weight - 0.8) < 1e-12);
  assert(partial.observed_signal_mask == NoveltyKnown);

  // All axes UNKNOWN must defer to Unresolved, not silently imply no bias.
  input.signals = {};
  input.signals.known_mask = 0;
  const auto unknown = CognitiveBiasEngine::evaluate(input);
  assert(unknown.accepted);
  assert(unknown.classification == CognitiveBiasClass::Unresolved);
  assert(unknown.membership_weight == 0.0);
  assert(unknown.observed_signal_mask == 0);

  // Target association is still available independently of unknown internal signals.
  input.has_target_cluster = true;
  input.distance = 1.0;
  input.metric = {CognitiveBiasMetricDirection::DistanceLowerIsCloser, 0.0, 1.0};
  const auto target_only = CognitiveBiasEngine::evaluate(input);
  assert(target_only.accepted);
  assert(target_only.classification == CognitiveBiasClass::Association);
  assert(std::abs(target_only.membership_weight - 1.0) < 1e-12);

  input.signals.known_mask = 0x80;
  assert(CognitiveBiasEngine::evaluate(input).error ==
      "COGNITIVE_BIAS_SIGNAL_MASK_INVALID");
  return 0;
}
