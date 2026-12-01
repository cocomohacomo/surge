#pragma once

#include "surge/cognitive_bias.hpp"
#include "surge/context_graph.hpp"
#include "surge/minimal_projection_admission.hpp"

#include <string>

namespace surge {

// Core Admission owns the final classification and membership decision.
// Projection contains only information, optional nearest-cluster hint and metric.
struct CoreAdmissionSignalSnapshot {
  CognitiveBiasSignals signals;
  CognitiveBiasMetric metric;
  std::string source_state_digest;
  std::string provider_id;
  std::string provider_version;
};

class CoreAdmissionSignalProvider {
 public:
  virtual ~CoreAdmissionSignalProvider() = default;
  virtual bool derive(const MinimalProjectionEnvelope& projection,
                     const CognitionObservation& graph_state,
                     CoreAdmissionSignalSnapshot& output,
                     std::string& error) const = 0;
};

struct CoreAdmissionDecision {
  bool evaluated{false};
  bool accepted{false};
  bool defer_to_unresolved{true};
  std::string error;
  std::string projection_id;
  std::string target_cluster;
  CognitiveBiasClass classification{CognitiveBiasClass::Unresolved};
  double membership_weight{0.0};
  double association_affinity{0.0};
  std::string policy_id;
  std::string policy_version;
  std::string signal_provider_id;
  std::string signal_provider_version;
  std::string signal_state_digest;
  std::uint8_t observed_signal_mask{0};
};

// Stateless decision stage. It does not commit graph/journal changes; the
// admission transaction owner consumes the immutable decision and commits it
// together with graph events in the next integration layer.
class CoreAdmissionEngine {
 public:
  static CoreAdmissionDecision evaluate(
      const MinimalProjectionEnvelope& projection,
      const CognitionObservation& graph_state,
      const CoreAdmissionSignalProvider& signal_provider,
      const CognitiveBiasPolicy& policy = {}) {
    CoreAdmissionDecision decision;
    decision.projection_id = projection.projection_id;
    if (projection.projection_id.empty() || projection.projection.information.empty()) {
      decision.error = "CORE_ADMISSION_PROJECTION_INVALID";
      return decision;
    }
    if (projection.projection.has_target_cluster && projection.projection.target_cluster.empty()) {
      decision.error = "CORE_ADMISSION_TARGET_INVALID";
      return decision;
    }
    if (!projection.projection.has_target_cluster && !projection.projection.target_cluster.empty()) {
      decision.error = "CORE_ADMISSION_NULL_TARGET_INVALID";
      return decision;
    }
    decision.target_cluster = projection.projection.has_target_cluster
        ? projection.projection.target_cluster : std::string{};
    CoreAdmissionSignalSnapshot snapshot;
    std::string error;
    if (!signal_provider.derive(projection, graph_state, snapshot, error)) {
      decision.error = error.empty() ? "CORE_ADMISSION_SIGNAL_DERIVATION_FAILED" : error;
      return decision;
    }
    if (snapshot.provider_id.empty() || snapshot.provider_version.empty() ||
        snapshot.source_state_digest.empty()) {
      decision.error = "CORE_ADMISSION_SIGNAL_PROVENANCE_INVALID";
      return decision;
    }
    if (snapshot.provider_id.empty() || snapshot.provider_version.empty() ||
        snapshot.source_state_digest.empty()) {
      decision.error = "CORE_ADMISSION_SIGNAL_PROVENANCE_INVALID";
      return decision;
    }
    CognitiveBiasInput input;
    input.has_target_cluster = projection.projection.has_target_cluster;
    if (input.has_target_cluster) input.distance = projection.projection.distance;
    input.metric = snapshot.metric;
    input.signals = snapshot.signals;
    const auto bias = CognitiveBiasEngine::evaluate(input, policy);
    decision.evaluated = true;
    decision.accepted = bias.accepted;
    decision.error = bias.error;
    decision.classification = bias.classification;
    decision.membership_weight = bias.membership_weight;
    decision.association_affinity = bias.association_affinity;
    decision.policy_id = bias.policy_id;
    decision.policy_version = bias.policy_version;
    decision.signal_provider_id = snapshot.provider_id;
    decision.signal_provider_version = snapshot.provider_version;
    decision.signal_state_digest = snapshot.source_state_digest;
    decision.observed_signal_mask = bias.observed_signal_mask;
    decision.defer_to_unresolved = !bias.accepted ||
        bias.classification == CognitiveBiasClass::Unresolved;
    return decision;
  }
};

}  // namespace surge
