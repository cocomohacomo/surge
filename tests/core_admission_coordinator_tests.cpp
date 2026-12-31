#include "surge/core_admission_coordinator.hpp"
#include "test_support.hpp"

#include <cstdio>
#include <string>

int main() {
  const std::string path = "core_admission_coordinator_test.journal";
  std::remove(path.c_str());
  {
    surge::EventJournal journal(path);
    surge::ContextGraph graph(journal);
    CHECK(graph.open());
    surge::SemanticDelta seed;
    seed.delta_id = "seed-cluster";
    seed.idempotency_key = "seed-cluster";
    seed.expected_state_version = graph.state_version();
    seed.nodes.push_back({surge::GraphNode{"cluster-dog",
        surge::NodeKind::Cluster, "dogs", {}}});
    CHECK(graph.apply(seed).committed);

    surge::MinimalProjectionEnvelope projection;
    projection.projection_id = "p1";
    projection.idempotency_key = "idem-p1";
    projection.context_id = "ctx";
    projection.projector_profile_id = "lexical";
    projection.projector_profile_version = "1";
    projection.inventory_revision = graph.state_version();
    projection.projection.information = "柴犬は犬です";
    projection.projection.has_target_cluster = true;
    projection.projection.target_cluster = "cluster-dog";
    projection.projection.distance = 0.2;

    surge::CoreAdmissionCoordinator coordinator(graph);
    const auto admitted = coordinator.admit(projection);
    CHECK(admitted.committed);
    CHECK(admitted.error.empty());
    CHECK(admitted.decision.evaluated);
    CHECK(admitted.information_node_id == "information:p1");
    CHECK(admitted.membership_cluster_id == "cluster-dog");
    const auto observation = graph.observe_cognition();
    bool information_found = false, membership_found = false;
    for (const auto& node : observation.nodes)
      if (node.id == "information:p1" && node.kind == surge::NodeKind::Entity)
        information_found = true;
    for (const auto& relation : observation.relations)
      if (relation.id == "membership:p1" &&
          relation.kind == surge::RelationKind::Contains &&
          relation.from == "cluster-dog" && relation.to == "information:p1" &&
          relation.weight == admitted.decision.membership_weight)
        membership_found = true;
    CHECK(information_found);
    CHECK(membership_found);
    const auto duplicate = coordinator.admit(projection);
    CHECK(duplicate.committed && duplicate.duplicate);
    CHECK(duplicate.decision.evaluated);
    CHECK(duplicate.decision.membership_weight == admitted.decision.membership_weight);

    auto stale = projection;
    stale.projection_id = "p-stale";
    stale.idempotency_key = "idem-stale";
    stale.inventory_revision = 0;
    CHECK(coordinator.admit(stale).error == "STALE_INVENTORY");

    auto no_target = projection;
    no_target.projection_id = "p2";
    no_target.idempotency_key = "idem-p2";
    no_target.inventory_revision = graph.state_version();
    no_target.projection.has_target_cluster = false;
    no_target.projection.target_cluster.clear();
    no_target.projection.distance = 0.0;
    const auto provisional = coordinator.admit(no_target);
    CHECK(provisional.committed);
    CHECK(provisional.membership_cluster_id ==
        "provisional:ctx:p2");
    CHECK(provisional.decision.classification != surge::CognitiveBiasClass::Association);
  }
  {
    surge::EventJournal journal(path);
    surge::ContextGraph recovered(journal);
    CHECK(recovered.open());
    const auto observation = recovered.observe_cognition();
    bool info1 = false, info2 = false, relation1 = false, relation2 = false;
    for (const auto& node : observation.nodes) {
      info1 = info1 || node.id == "information:p1";
      info2 = info2 || node.id == "information:p2";
    }
    for (const auto& relation : observation.relations) {
      relation1 = relation1 || relation.id == "membership:p1";
      relation2 = relation2 || relation.id == "membership:p2";
    }
    CHECK(info1 && info2 && relation1 && relation2);
  }
  std::remove(path.c_str());
  return 0;
}
