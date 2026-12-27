#include "surge/core_admission.hpp"
#include "test_support.hpp"
#include <cmath>
#include <string>

class TestSignalProvider final : public surge::CoreAdmissionSignalProvider {
 public:
  bool derive(const surge::MinimalProjectionEnvelope&,
      const surge::CognitionObservation&, surge::CoreAdmissionSignalSnapshot& out,
      std::string&) const override {
    out.provider_id = "test-core-signals";
    out.provider_version = "1";
    out.source_state_digest = "graph-state-digest";
    out.signals.known_mask = surge::NoveltyKnown;
    out.signals.novelty = 0.7;
    out.metric = {surge::CognitiveBiasMetricDirection::DistanceLowerIsCloser, 0.0, 100.0};
    return true;
  }
};

int main() {
  surge::MinimalProjectionEnvelope projection;
  projection.projection_id = "projection-core-test";
  projection.projection.information = "new information";
  projection.projection.has_target_cluster = false;
  projection.projection.target_cluster.clear();
  projection.projection.distance = 0.0;
  surge::CognitionObservation state;
  TestSignalProvider provider;
  const auto decision = surge::CoreAdmissionEngine::evaluate(projection, state, provider);
  CHECK(decision.evaluated && decision.accepted);
  CHECK(!decision.defer_to_unresolved);
  CHECK(decision.classification == surge::CognitiveBiasClass::Novelty);
  CHECK(std::abs(decision.membership_weight - 0.7) < 1e-12);
  CHECK(decision.signal_state_digest == "graph-state-digest");

  // A provider that reports no observed axes causes safe unresolved deferral.
  class UnknownProvider final : public surge::CoreAdmissionSignalProvider {
   public:
    bool derive(const surge::MinimalProjectionEnvelope&, const surge::CognitionObservation&,
        surge::CoreAdmissionSignalSnapshot& out, std::string&) const override {
      out.provider_id = "unknown-provider";
      out.provider_version = "1";
      out.source_state_digest = "graph-state-unknown";
      out.signals.known_mask = 0;
      return true;
    }
  } unknown;
  const auto unresolved = surge::CoreAdmissionEngine::evaluate(projection, state, unknown);
  CHECK(unresolved.evaluated && unresolved.accepted && unresolved.defer_to_unresolved);
  CHECK(unresolved.classification == surge::CognitiveBiasClass::Unresolved);
  CHECK(unresolved.membership_weight == 0.0);
  return 0;
}
