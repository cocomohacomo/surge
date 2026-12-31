#pragma once

#include "surge/core_admission.hpp"
#include "surge/context_graph.hpp"
#include "surge/sha256.hpp"

#include <cmath>
#include <iomanip>
#include <sstream>
#include <string>
#include <utility>

namespace surge {

// Derives only observable signals from a complete, detached Core graph snapshot.
// Unknown axes remain UNKNOWN; no model or external signal provider is required.
class GraphDerivedCoreSignalProvider final : public CoreAdmissionSignalProvider {
 public:
  bool derive(const MinimalProjectionEnvelope& projection,
              const CognitionObservation& graph_state,
              CoreAdmissionSignalSnapshot& output,
              std::string& error) const override {
    if (!graph_state.complete) {
      error = "OBSERVATION_INCOMPLETE";
      return false;
    }
    std::ostringstream state;
    state << graph_state.state_version << ';';
    std::size_t exact_matches = 0;
    for (const auto& node : graph_state.nodes) {
      state << node.id.size() << ':' << node.id << ':'
            << static_cast<int>(node.kind) << ':'
            << node.content.size() << ':' << node.content << ';';
      if (node.content == projection.projection.information) ++exact_matches;
    }
    for (const auto& relation : graph_state.relations) {
      state << std::quoted(relation.id) << ':'
            << static_cast<int>(relation.kind) << ':'
            << std::quoted(relation.from) << ':' << std::quoted(relation.to) << ':'
            << std::setprecision(17) << relation.weight << ';';
    }
    output.source_state_digest = sha256_hex(state.str());
    output.provider_id = "surge.graph-derived-signals";
    output.provider_version = "1.0.0";
    output.metric.direction = CognitiveBiasMetricDirection::DistanceLowerIsCloser;
    output.metric.minimum = 0.0;
    output.metric.maximum = 1.0;

    output.signals.novelty = exact_matches == 0 ? 1.0 : 0.0;
    output.signals.known_mask |= NoveltyKnown;
    output.signals.recurrence = exact_matches > 1 ? 1.0 : exact_matches == 1 ? 0.5 : 0.0;
    output.signals.known_mask |= RecurrenceKnown;
    if (!graph_state.active_interest_ids.empty()) {
      output.signals.interest_activation = 1.0;
      output.signals.known_mask |= InterestActivationKnown;
    }
    if (!graph_state.active_question_ids.empty()) {
      output.signals.unresolved_question_pressure = 1.0;
      output.signals.known_mask |= QuestionPressureKnown;
    }
    if (graph_state.current_focus && projection.projection.has_target_cluster) {
      output.signals.focus_alignment =
          graph_state.current_focus->cluster_id == projection.projection.target_cluster
              ? 1.0 : 0.0;
      output.signals.known_mask |= FocusAlignmentKnown;
    }
    error.clear();
    return true;
  }
};

struct CoreAdmissionResult {
  bool committed{false};
  bool duplicate{false};
  std::uint64_t state_version{0};
  std::string information_node_id;
  std::string membership_cluster_id;
  CoreAdmissionDecision decision;
  std::string error;
};

// Production vertical slice: validate the graph inventory, derive signals,
// decide in Core, then commit Information + Membership + provenance + decision
// in the same ContextGraph/Journal transaction.
class CoreAdmissionCoordinator {
 public:
  explicit CoreAdmissionCoordinator(ContextGraph& graph,
      CognitiveBiasPolicy policy = {})
      : graph_(graph), policy_(std::move(policy)) {}

  CoreAdmissionResult admit(const MinimalProjectionEnvelope& projection) {
    CoreAdmissionResult result;
    result.state_version = graph_.state_version();
    if (projection.projection_id.empty() || projection.idempotency_key.empty() ||
        projection.context_id.empty() || projection.projector_profile_id.empty() ||
        projection.projector_profile_version.empty() ||
        !std::isfinite(projection.projection.distance) ||
        projection.projection.information.find_first_not_of(" \t\r\n") == std::string::npos) {
      result.error = "INVALID_ENVELOPE";
      return result;
    }
    const auto projection_payload = encode_projection(projection);
    for (const auto& event : graph_.journal_events()) {
      if (event.kind != "CORE_ADMISSION_PROJECTION_V1") continue;
      std::istringstream prior(event.payload);
      std::string magic, prior_id, prior_key;
      if (!(prior >> magic >> std::quoted(prior_id) >> std::quoted(prior_key))) {
        result.error = "JOURNAL_ADMISSION_PROJECTION_CORRUPT";
        return result;
      }
      if (prior_id == projection.projection_id) {
        if (event.payload != projection_payload) {
          result.error = "PROJECTION_ID_REUSED";
          return result;
        }
        bool decision_found = false;
        for (const auto& decision_event : graph_.journal_events()) {
          if (decision_event.event_id !=
              "core-admission-decision:" + projection.projection_id ||
              decision_event.kind != "CORE_ADMISSION_DECISION_V1") continue;
          std::istringstream in(decision_event.payload);
          std::string decision_magic, decision_projection, classification;
          unsigned mask = 0;
          std::uint64_t source_state_version = 0;
          if (!(in >> decision_magic >> std::quoted(decision_projection) >>
                source_state_version >> result.decision.signal_state_digest >> std::quoted(result.decision.policy_id) >>
                std::quoted(result.decision.policy_version) >>
                std::quoted(result.decision.signal_provider_id) >>
                std::quoted(result.decision.signal_provider_version) >> mask >>
                std::quoted(classification) >> result.decision.membership_weight >>
                result.decision.association_affinity) ||
              decision_magic != "CAD1" || decision_projection != projection.projection_id ||
              source_state_version > graph_.state_version() || mask > 255U) {
            result.error = "JOURNAL_ADMISSION_DECISION_CORRUPT";
            return result;
          }
          if (classification == "ASSOCIATION") result.decision.classification = CognitiveBiasClass::Association;
          else if (classification == "FOCUS") result.decision.classification = CognitiveBiasClass::Focus;
          else if (classification == "INTEREST") result.decision.classification = CognitiveBiasClass::Interest;
          else if (classification == "QUESTION_PRESSURE") result.decision.classification = CognitiveBiasClass::QuestionPressure;
          else if (classification == "NOVELTY") result.decision.classification = CognitiveBiasClass::Novelty;
          else if (classification == "RECURRENCE") result.decision.classification = CognitiveBiasClass::Recurrence;
          else if (classification == "UNRESOLVED") result.decision.classification = CognitiveBiasClass::Unresolved;
          else { result.error = "JOURNAL_ADMISSION_DECISION_CORRUPT"; return result; }
          result.decision.evaluated = true;
          result.decision.accepted = true;
          result.decision.defer_to_unresolved =
              result.decision.classification == CognitiveBiasClass::Unresolved;
          result.decision.observed_signal_mask = static_cast<std::uint8_t>(mask);
          result.decision.projection_id = projection.projection_id;
          decision_found = true;
          break;
        }
        if (!decision_found) {
          result.error = "JOURNAL_ADMISSION_DECISION_MISSING";
          return result;
        }
        result.committed = true;
        result.duplicate = true;
        result.state_version = graph_.state_version();
        result.information_node_id = "information:" + projection.projection_id;
        result.membership_cluster_id = projection.projection.has_target_cluster
            ? projection.projection.target_cluster
            : "provisional:" + projection.context_id + ":" + projection.projection_id;
        return result;
      }
      if (prior_key == projection.idempotency_key) {
        result.error = "IDEMPOTENCY_KEY_REUSED";
        return result;
      }
    }
    const auto observation = graph_.observe_cognition();
    if (!observation.complete) {
      result.error = "OBSERVATION_INCOMPLETE";
      return result;
    }
    if (projection.inventory_revision != observation.state_version) {
      result.error = "STALE_INVENTORY";
      return result;
    }
    if (projection.projection.has_target_cluster) {
      bool found = false;
      for (const auto& node : observation.nodes) {
        if (node.id == projection.projection.target_cluster &&
            (node.kind == NodeKind::Cluster || node.kind == NodeKind::ChaosCluster)) {
          found = true;
          break;
        }
      }
      if (!found) {
        result.error = "UNKNOWN_TARGET";
        return result;
      }
      if (!std::isfinite(projection.projection.distance) ||
          projection.projection.distance < 0.0 || projection.projection.distance > 1.0) {
        result.error = "INVALID_ENVELOPE";
        return result;
      }
    }

    GraphDerivedCoreSignalProvider provider;
    result.decision = CoreAdmissionEngine::evaluate(projection, observation, provider, policy_);
    if (!result.decision.evaluated || !result.decision.accepted) {
      result.error = result.decision.error.empty() ? "DECISION_FAILURE" : result.decision.error;
      return result;
    }

    const auto information_id = "information:" + projection.projection_id;
    const auto cluster_id = projection.projection.has_target_cluster
        ? projection.projection.target_cluster
        : "provisional:" + projection.context_id + ":" + projection.projection_id;
    const auto relation_id = "membership:" + projection.projection_id;
    SemanticDelta delta;
    delta.delta_id = "core-admission:" + projection.projection_id;
    delta.idempotency_key = projection.idempotency_key;
    delta.expected_state_version = observation.state_version;
    if (!projection.projection.has_target_cluster) {
      delta.nodes.push_back({GraphNode{cluster_id, NodeKind::Cluster,
          "PROVISIONAL_SINGLETON", {}}});
    }
    delta.nodes.push_back({GraphNode{information_id, NodeKind::Entity,
        projection.projection.information, {}}});
    delta.relations.push_back({GraphRelation{relation_id, RelationKind::Contains,
        cluster_id, information_id, result.decision.membership_weight}});

    std::ostringstream decision_payload;
    decision_payload << "CAD1 " << std::quoted(projection.projection_id) << ' '
        << observation.state_version << ' '
        << std::quoted(result.decision.signal_state_digest) << ' '
        << std::quoted(result.decision.policy_id) << ' '
        << std::quoted(result.decision.policy_version) << ' '
        << std::quoted(result.decision.signal_provider_id) << ' '
        << std::quoted(result.decision.signal_provider_version) << ' '
        << static_cast<unsigned>(result.decision.observed_signal_mask) << ' '
        << std::quoted(cognitive_bias_class_name(result.decision.classification)) << ' '
        << std::setprecision(17) << result.decision.membership_weight << ' '
        << result.decision.association_affinity;
    const std::vector<JournalEvent> extra = {
      {"core-admission-projection:" + projection.projection_id,
       "CORE_ADMISSION_PROJECTION_V1", projection_payload},
      {"core-admission-decision:" + projection.projection_id,
       "CORE_ADMISSION_DECISION_V1", decision_payload.str()}
    };
    const auto committed = graph_.apply_with_events(delta, extra);
    result.state_version = committed.state_version;
    result.committed = committed.committed;
    result.duplicate = committed.duplicate;
    result.information_node_id = information_id;
    result.membership_cluster_id = cluster_id;
    result.error = committed.error;
    return result;
  }

 private:
  static std::string encode_projection(const MinimalProjectionEnvelope& projection) {
    std::ostringstream out;
    out << "CAP1 " << std::quoted(projection.projection_id) << ' '
        << std::quoted(projection.idempotency_key) << ' '
        << std::quoted(projection.context_id) << ' '
        << std::quoted(projection.projector_profile_id) << ' '
        << std::quoted(projection.projector_profile_version) << ' '
        << projection.inventory_revision << ' '
        << std::quoted(projection.projection.information) << ' '
        << (projection.projection.has_target_cluster ? 1 : 0) << ' '
        << std::quoted(projection.projection.target_cluster) << ' '
        << std::setprecision(17) << projection.projection.distance;
    return out.str();
  }

  ContextGraph& graph_;
  CognitiveBiasPolicy policy_;
};

}  // namespace surge
