#include "surge/cluster_retention.hpp"
#include <algorithm>
#include "test_support.hpp"
#include <cstdio>
#include <limits>
#include <string>
#include <vector>
using namespace surge;
int main(){
 const std::string path="cluster_retention_test.journal";std::remove(path.c_str());
 {
  EventJournal journal(path);CHECK(journal.open());ContextGraph graph(journal);CHECK(graph.open());
  SemanticDelta seed;seed.delta_id="cluster-retention-seed";seed.idempotency_key="cluster-retention-seed-key";seed.expected_state_version=graph.state_version();
  seed.nodes={
   {{"root",NodeKind::Cluster,"stream root",{}}},{{"focus-child",NodeKind::Cluster,"active focus",{}}},
   {{"question-child",NodeKind::Cluster,"unresolved question",{}}},{{"dependency-child",NodeKind::Cluster,"one-hop dependency",{}}},
   {{"low-a",NodeKind::Cluster,"low importance",{}}},{{"low-b",NodeKind::ChaosCluster,"low importance chaos",{}}},{{"archived",NodeKind::Cluster,"old archived topic",{}}},
   {{"q-open",NodeKind::Question,"unresolved question",{}}},{{"aspect-open",NodeKind::QuestionAspect,"open aspect",{"q-open"}}},
   {{"focus-interest",NodeKind::Interest,"active focus interest",{"aspect-open","focus-child"}}},
   {{"shared-evidence",NodeKind::Evidence,"shared provenance",{}}},{{"archived-shared-evidence",NodeKind::Evidence,"archived shared provenance",{}}}
  };
  seed.relations={
   {{"root-focus",RelationKind::Contains,"root","focus-child"}},{{"root-question",RelationKind::Contains,"root","question-child"}},
   {{"root-dependency",RelationKind::Contains,"root","dependency-child"}},{{"root-low-a",RelationKind::Contains,"root","low-a"}},
   {{"root-low-b",RelationKind::Contains,"root","low-b"}},{{"root-archived",RelationKind::Contains,"root","archived"}},{{"question-membership",RelationKind::Contains,"question-child","q-open"}},
   {{"focus-dependency",RelationKind::DependsOn,"focus-child","dependency-child"}},
   {{"focus-interest-membership",RelationKind::Contains,"focus-child","focus-interest"}},
   {{"shared-a",RelationKind::Contains,"low-a","shared-evidence"}},{{"shared-b",RelationKind::Contains,"low-b","shared-evidence"}},{{"archived-shared",RelationKind::Contains,"archived","archived-shared-evidence"}},{{"low-b-archived-shared",RelationKind::Contains,"low-b","archived-shared-evidence"}},{{"low-a-archived-shared",RelationKind::Contains,"low-a","archived-shared-evidence"}}
  };
  seed.focus=SetFocus{{"focus-child","focus-interest",false}};CHECK(graph.apply(seed).committed);
  SemanticDelta archive;archive.delta_id="archive-existing";archive.idempotency_key="archive-existing";archive.expected_state_version=graph.state_version();
  ClusterLifecycleRecord archived_record;archived_record.cluster_id="archived";archived_record.state=ClusterLifecycleState::Archived;archived_record.revision=1;archived_record.recorded_at="2026-11-20T00:00:00Z";archived_record.reason="retired by policy";archived_record.provenance_digest=std::string(64,'a');std::string lifecycle_error;
  CHECK(graph.append_cluster_lifecycle(archive,archived_record,"archived-life","archived-life-edge",lifecycle_error));CHECK(graph.apply(archive).committed);
  const std::vector<ClusterRetentionCandidate> candidates={
   {"root",0.0,1,false},{"focus-child",0.0,1,false},{"question-child",0.0,1,false},
   {"dependency-child",0.0,1,false},{"low-a",0.1,1,false},{"low-b",0.9,1,false},{"archived",100.0,999,false}
  };
  const auto plan=ClusterRetentionPlanner::plan(graph,candidates,5);CHECK(plan.accepted);
  CHECK(plan.retained_cluster_ids.size()==5);CHECK(plan.forget_cluster_ids.size()==2);CHECK(plan.already_inactive_cluster_ids.size()==1&&plan.already_inactive_cluster_ids.front()=="archived");
  CHECK(std::find(plan.forget_cluster_ids.begin(),plan.forget_cluster_ids.end(),"low-a")!=plan.forget_cluster_ids.end());
  CHECK(std::find(plan.forget_cluster_ids.begin(),plan.forget_cluster_ids.end(),"low-b")!=plan.forget_cluster_ids.end());
  CHECK(std::find(plan.restore_cluster_ids.begin(),plan.restore_cluster_ids.end(),"archived")!=plan.restore_cluster_ids.end());
  CHECK(plan.protected_cluster_ids.size()==4);
  CHECK(plan.preserved_shared_member_ids.size()==1);
  auto importance_over_restore=candidates;
  for(auto& candidate:importance_over_restore){if(candidate.cluster_id=="archived")candidate.retention_priority=0.01;if(candidate.cluster_id=="low-b")candidate.retention_priority=0.9;}
  const auto importance_plan=ClusterRetentionPlanner::plan(graph,importance_over_restore,5);
  CHECK(importance_plan.accepted);
  CHECK(std::find(importance_plan.retained_cluster_ids.begin(),importance_plan.retained_cluster_ids.end(),"low-b")!=importance_plan.retained_cluster_ids.end());
  CHECK(std::find(importance_plan.restore_cluster_ids.begin(),importance_plan.restore_cluster_ids.end(),"archived")==importance_plan.restore_cluster_ids.end());
  CHECK(std::find(plan.preserved_shared_member_ids.begin(),plan.preserved_shared_member_ids.end(),"shared-evidence")==plan.preserved_shared_member_ids.end());
  CHECK(std::find(plan.preserved_shared_member_ids.begin(),plan.preserved_shared_member_ids.end(),"archived-shared-evidence")!=plan.preserved_shared_member_ids.end());
  auto pinned_archived=candidates;for(auto& candidate:pinned_archived)if(candidate.cluster_id=="archived")candidate.pinned=true;
  const auto protected_inactive=ClusterRetentionPlanner::plan(graph,pinned_archived,10);
  CHECK(!protected_inactive.accepted&&protected_inactive.error=="CLUSTER_RETENTION_PROTECTED_INACTIVE_CLUSTER");
  auto knowledge_candidates=candidates;for(auto& candidate:knowledge_candidates)if(candidate.cluster_id=="low-a")candidate.knowledge_cluster=true;
  const auto knowledge_plan=ClusterRetentionPlanner::plan(graph,knowledge_candidates,6);
  CHECK(knowledge_plan.accepted);
  CHECK(std::find(knowledge_plan.protected_cluster_ids.begin(),knowledge_plan.protected_cluster_ids.end(),"low-a")!=knowledge_plan.protected_cluster_ids.end());
  CHECK(std::find(knowledge_plan.restore_cluster_ids.begin(),knowledge_plan.restore_cluster_ids.end(),"archived")!=knowledge_plan.restore_cluster_ids.end());
  CHECK(std::find(knowledge_plan.forget_cluster_ids.begin(),knowledge_plan.forget_cluster_ids.end(),"low-b")!=knowledge_plan.forget_cluster_ids.end());
  CHECK(graph.nodes().count("low-a")==1);
  const auto floor=ClusterRetentionPlanner::plan(graph,candidates,3);CHECK(!floor.accepted);
  CHECK(floor.error=="CLUSTER_RETENTION_PROTECTED_FLOOR_EXCEEDED");
  auto invalid=candidates;invalid.push_back({"low-a",1.0,2,false});
  const auto duplicate=ClusterRetentionPlanner::plan(graph,invalid,10);CHECK(!duplicate.accepted);
  CHECK(duplicate.error=="CLUSTER_RETENTION_DUPLICATE_CANDIDATE");
  invalid=candidates;invalid.front().retention_priority=std::numeric_limits<double>::quiet_NaN();
  const auto non_finite=ClusterRetentionPlanner::plan(graph,invalid,10);CHECK(!non_finite.accepted);
  CHECK(non_finite.error=="CLUSTER_RETENTION_CANDIDATE_INVALID");
  auto incomplete=candidates;incomplete.pop_back();
  const auto missing=ClusterRetentionPlanner::plan(graph,incomplete,10);CHECK(!missing.accepted);
  CHECK(missing.error=="CLUSTER_RETENTION_CANDIDATE_SET_INCOMPLETE");
 }
 std::remove(path.c_str());return 0;
}
