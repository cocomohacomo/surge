#pragma once

#include <algorithm>
#include <cstddef>
#include <cmath>
#include <cstdint>
#include <optional>
#include <string>

namespace surge {

enum class CognitiveBiasMetricDirection {
  DistanceLowerIsCloser,
  SimilarityHigherIsCloser
};

enum class CognitiveBiasClass {
  Association, Focus, Interest, QuestionPressure, Novelty, Recurrence, Unresolved
};

enum CognitiveBiasSignalBit : std::uint8_t {
  FocusAlignmentKnown = 1U << 0,
  InterestActivationKnown = 1U << 1,
  QuestionPressureKnown = 1U << 2,
  NoveltyKnown = 1U << 3,
  RecurrenceKnown = 1U << 4,
  AllCognitiveBiasSignalsKnown = (1U << 5) - 1U
};

struct CognitiveBiasMetric {
  CognitiveBiasMetricDirection direction{CognitiveBiasMetricDirection::SimilarityHigherIsCloser};
  double minimum{0.0};
  double maximum{1.0};
};

struct CognitiveBiasSignals {
  // Values are meaningful only when the corresponding known_mask bit is set.
  // Default preserves legacy callers that explicitly supply complete signals.
  double focus_alignment{0.0};
  double interest_activation{0.0};
  double unresolved_question_pressure{0.0};
  double novelty{0.0};
  double recurrence{0.0};
  std::uint8_t known_mask{AllCognitiveBiasSignalsKnown};
};

struct CognitiveBiasPolicy {
  std::string policy_id{"surge-cognitive-bias"};
  std::string policy_version{"0.1.0"};
  double association_weight{0.35};
  double focus_weight{0.20};
  double interest_weight{0.15};
  double question_weight{0.15};
  double novelty_weight{0.10};
  double recurrence_weight{0.05};
};

struct CognitiveBiasInput {
  bool has_target_cluster{false};
  std::optional<double> distance;
  CognitiveBiasMetric metric;
  CognitiveBiasSignals signals;
};

struct CognitiveBiasResult {
  bool accepted{false};
  std::string error;
  CognitiveBiasClass classification{CognitiveBiasClass::Unresolved};
  double membership_weight{0.0};
  double association_affinity{0.0};
  std::string policy_id;
  std::string policy_version;
  CognitiveBiasSignals evaluated_signals;
  std::uint8_t observed_signal_mask{0};
  double association_contribution{0.0};
  double focus_contribution{0.0};
  double interest_contribution{0.0};
  double question_contribution{0.0};
  double novelty_contribution{0.0};
  double recurrence_contribution{0.0};
};

class CognitiveBiasEngine {
 public:
  static CognitiveBiasResult evaluate(const CognitiveBiasInput& input,
                                    const CognitiveBiasPolicy& policy = {}) {
    CognitiveBiasResult result;
    result.policy_id = policy.policy_id;
    result.policy_version = policy.policy_version;
    if (policy.policy_id.empty() || policy.policy_version.empty()) {
      result.error = "COGNITIVE_BIAS_POLICY_IDENTITY_INVALID";
      return result;
    }
    const double weights[] = {policy.association_weight, policy.focus_weight,
      policy.interest_weight, policy.question_weight, policy.novelty_weight,
      policy.recurrence_weight};
    for (double weight : weights) {
      if (!std::isfinite(weight) || weight < 0.0) {
        result.error = "COGNITIVE_BIAS_POLICY_WEIGHT_INVALID";
        return result;
      }
    }
    const auto mask = input.signals.known_mask;
    if ((mask & static_cast<std::uint8_t>(~AllCognitiveBiasSignalsKnown)) != 0U) {
      result.error = "COGNITIVE_BIAS_SIGNAL_MASK_INVALID";
      return result;
    }
    const double values[] = {input.signals.focus_alignment,
      input.signals.interest_activation, input.signals.unresolved_question_pressure,
      input.signals.novelty, input.signals.recurrence};
    const std::uint8_t bits[] = {FocusAlignmentKnown, InterestActivationKnown,
      QuestionPressureKnown, NoveltyKnown, RecurrenceKnown};
    for (std::size_t i = 0; i < 5; ++i) {
      if ((mask & bits[i]) == 0U) continue;
      if (!std::isfinite(values[i]) || values[i] < 0.0 || values[i] > 1.0) {
        result.error = "COGNITIVE_BIAS_SIGNAL_OUT_OF_RANGE";
        return result;
      }
    }

    if (input.has_target_cluster) {
      if (!input.distance || !std::isfinite(*input.distance) ||
          !std::isfinite(input.metric.minimum) || !std::isfinite(input.metric.maximum) ||
          input.metric.maximum <= input.metric.minimum ||
          *input.distance < input.metric.minimum || *input.distance > input.metric.maximum) {
        result.error = "COGNITIVE_BIAS_DISTANCE_PROFILE_INVALID";
        return result;
      }
      const double normalized = (*input.distance - input.metric.minimum) /
          (input.metric.maximum - input.metric.minimum);
      result.association_affinity =
        input.metric.direction == CognitiveBiasMetricDirection::DistanceLowerIsCloser
            ? 1.0 - normalized : normalized;
    } else if (input.distance) {
      result.error = "COGNITIVE_BIAS_DISTANCE_WITHOUT_TARGET";
      return result;
    }

    result.evaluated_signals = input.signals;
    result.observed_signal_mask = mask;
    result.association_contribution = input.has_target_cluster
        ? policy.association_weight * result.association_affinity : 0.0;
    const double contributions[] = {result.association_contribution,
      (mask & FocusAlignmentKnown) ? policy.focus_weight * values[0] : 0.0,
      (mask & InterestActivationKnown) ? policy.interest_weight * values[1] : 0.0,
      (mask & QuestionPressureKnown) ? policy.question_weight * values[2] : 0.0,
      (mask & NoveltyKnown) ? policy.novelty_weight * values[3] : 0.0,
      (mask & RecurrenceKnown) ? policy.recurrence_weight * values[4] : 0.0};
    const double active_weights[] = {input.has_target_cluster ? policy.association_weight : 0.0,
      (mask & FocusAlignmentKnown) ? policy.focus_weight : 0.0,
      (mask & InterestActivationKnown) ? policy.interest_weight : 0.0,
      (mask & QuestionPressureKnown) ? policy.question_weight : 0.0,
      (mask & NoveltyKnown) ? policy.novelty_weight : 0.0,
      (mask & RecurrenceKnown) ? policy.recurrence_weight : 0.0};
    const CognitiveBiasClass classes[] = {
      CognitiveBiasClass::Association, CognitiveBiasClass::Focus,
      CognitiveBiasClass::Interest, CognitiveBiasClass::QuestionPressure,
      CognitiveBiasClass::Novelty, CognitiveBiasClass::Recurrence};
    double total = 0.0, active_weight_sum = 0.0, strongest = 0.0;
    std::size_t selected = 0;
    bool any_observed = input.has_target_cluster;
    for (std::size_t i = 0; i < 6; ++i) {
      total += contributions[i];
      active_weight_sum += active_weights[i];
      if (active_weights[i] > 0.0) any_observed = true;
      if (contributions[i] > strongest) { strongest = contributions[i]; selected = i; }
    }
    if (active_weight_sum > 0.0) {
      result.membership_weight = std::clamp(total / active_weight_sum, 0.0, 1.0);
    }
    result.classification = strongest <= 0.0 || !any_observed
        ? CognitiveBiasClass::Unresolved : classes[selected];
    result.accepted = true;
    result.error.clear();
    return result;
  }
};

inline const char* cognitive_bias_class_name(CognitiveBiasClass value) {
  switch (value) {
    case CognitiveBiasClass::Association: return "ASSOCIATION";
    case CognitiveBiasClass::Focus: return "FOCUS";
    case CognitiveBiasClass::Interest: return "INTEREST";
    case CognitiveBiasClass::QuestionPressure: return "QUESTION_PRESSURE";
    case CognitiveBiasClass::Novelty: return "NOVELTY";
    case CognitiveBiasClass::Recurrence: return "RECURRENCE";
    case CognitiveBiasClass::Unresolved: return "UNRESOLVED";
  }
  return "UNRESOLVED";
}

}  // namespace surge
