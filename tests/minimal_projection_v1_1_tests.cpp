#include "surge/minimal_projection_v1_1.hpp"

#include <cassert>
#include <limits>

int main() {
  using namespace surge;
  MinimalProjectionV11 value;
  value.packet_id = "pkt-1";
  value.idempotency_key = "idem-1";
  value.source_id = "projector-1";
  value.observed_at = "2026-12-05T05:00:00+09:00";
  value.information = "柴犬";
  value.target_cluster = "cluster-dog";
  value.distance = 0.0;
  value.projector_profile = {"embed-ja", "1.2", "cosine-distance", "1",
      "distance_lower_is_closer", "0..2", "none"};
  value.inventory_revision = "inventory-42";

  assert(validate_minimal_projection_v11(value) == MinimalProjectionV11Error::None);
  assert(value.distance.has_value() && *value.distance == 0.0);
  assert(minimal_projection_inventory_is_current(value, "inventory-42"));
  assert(!minimal_projection_inventory_is_current(value, "inventory-41"));

  auto no_target = value;
  no_target.target_cluster.reset();
  no_target.distance.reset();
  assert(validate_minimal_projection_v11(no_target) == MinimalProjectionV11Error::None);

  no_target.distance = 0.0;
  assert(validate_minimal_projection_v11(no_target) ==
      MinimalProjectionV11Error::TargetDistanceMismatch);
  auto no_distance = value;
  no_distance.distance.reset();
  assert(validate_minimal_projection_v11(no_distance) ==
      MinimalProjectionV11Error::TargetDistanceMismatch);

  auto non_finite = value;
  non_finite.distance = std::numeric_limits<double>::infinity();
  assert(validate_minimal_projection_v11(non_finite) ==
      MinimalProjectionV11Error::DistanceNotFinite);

  auto blank = value;
  blank.information = " \t ";
  assert(validate_minimal_projection_v11(blank) ==
      MinimalProjectionV11Error::InformationBlank);

  auto invalid_profile = value;
  invalid_profile.projector_profile.normalization_id.clear();
  assert(validate_minimal_projection_v11(invalid_profile) ==
      MinimalProjectionV11Error::MetricProfileInvalid);

  auto other_profile = value.projector_profile;
  other_profile.metric_version = "2";
  assert(!value.projector_profile.comparable_to(other_profile));
  assert(value.projector_profile.comparable_to(value.projector_profile));

  MinimalProjectionInventoryV11 inventory{"inventory-42", {"cluster-dog", "cluster-cat"}};
  assert(validate_minimal_projection_v11_against_inventory(value, inventory) ==
      MinimalProjectionV11Error::None);
  auto stale_inventory = inventory;
  stale_inventory.revision = "inventory-41";
  assert(validate_minimal_projection_v11_against_inventory(value, stale_inventory) ==
      MinimalProjectionV11Error::StaleInventoryRevision);
  auto unknown_target = value;
  unknown_target.target_cluster = "cluster-unknown";
  assert(validate_minimal_projection_v11_against_inventory(unknown_target, inventory) ==
      MinimalProjectionV11Error::UnknownTargetCluster);
  auto no_target_inventory = value;
  no_target_inventory.target_cluster.reset();
  no_target_inventory.distance.reset();
  assert(validate_minimal_projection_v11_against_inventory(no_target_inventory, inventory) ==
      MinimalProjectionV11Error::None);
  return 0;
}
