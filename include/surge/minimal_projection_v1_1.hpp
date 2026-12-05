#pragma once

#include <cmath>
#include <cstdint>
#include <optional>
#include <string>

namespace surge {

// Canonical v1.1.0 wire-level metric identity. The profile belongs to the
// projector envelope; Core consumes it as immutable measurement provenance.
struct MinimalProjectionMetricProfileV11 {
  std::string projector_id;
  std::string projector_version;
  std::string metric_id;
  std::string metric_version;
  std::string direction;
  std::string scale;
  std::string normalization_id;

  bool valid() const {
    return !projector_id.empty() && !projector_version.empty() &&
        !metric_id.empty() && !metric_version.empty() &&
        (direction == "distance_lower_is_closer" ||
         direction == "similarity_higher_is_closer") &&
        !scale.empty() && !normalization_id.empty();
  }

  bool comparable_to(const MinimalProjectionMetricProfileV11& other) const {
    return valid() && other.valid() &&
        projector_id == other.projector_id &&
        projector_version == other.projector_version &&
        metric_id == other.metric_id &&
        metric_version == other.metric_version &&
        direction == other.direction && scale == other.scale &&
        normalization_id == other.normalization_id;
  }
};

// Typed C++ representation of schemas/surge-v1.1-projection.schema.json.
// Optional target/distance removes the legacy bool + sentinel-double ambiguity.
struct MinimalProjectionV11 {
  std::string schema_version{"1.1.0"};
  std::string packet_id;
  std::string idempotency_key;
  std::string source_id;
  std::string observed_at;
  std::string information;
  std::optional<std::string> target_cluster;
  std::optional<double> distance;
  MinimalProjectionMetricProfileV11 projector_profile;
  std::string inventory_revision;
  std::optional<std::uint64_t> source_sequence;
  std::optional<std::string> information_digest;
};

enum class MinimalProjectionV11Error {
  None,
  SchemaVersionInvalid,
  MissingEnvelopeField,
  InformationBlank,
  TargetBlank,
  TargetDistanceMismatch,
  DistanceNotFinite,
  MetricProfileInvalid,
  InventoryRevisionMissing
};

inline MinimalProjectionV11Error validate_minimal_projection_v11(
    const MinimalProjectionV11& value) {
  if (value.schema_version != "1.1.0")
    return MinimalProjectionV11Error::SchemaVersionInvalid;
  if (value.packet_id.empty() || value.idempotency_key.empty() ||
      value.source_id.empty() || value.observed_at.empty())
    return MinimalProjectionV11Error::MissingEnvelopeField;
  if (value.information.find_first_not_of(" \t\r\n") == std::string::npos)
    return MinimalProjectionV11Error::InformationBlank;
  if (value.target_cluster &&
      value.target_cluster->find_first_not_of(" \t\r\n") == std::string::npos)
    return MinimalProjectionV11Error::TargetBlank;
  if (value.target_cluster.has_value() != value.distance.has_value())
    return MinimalProjectionV11Error::TargetDistanceMismatch;
  if (value.distance && !std::isfinite(*value.distance))
    return MinimalProjectionV11Error::DistanceNotFinite;
  if (!value.projector_profile.valid())
    return MinimalProjectionV11Error::MetricProfileInvalid;
  if (value.inventory_revision.empty())
    return MinimalProjectionV11Error::InventoryRevisionMissing;
  return MinimalProjectionV11Error::None;
}

// Inventory freshness is a separate admission-time check, not schema
// validation. A caller must compare the opaque revision with its own inventory.
inline bool minimal_projection_inventory_is_current(
    const MinimalProjectionV11& value, const std::string& current_revision) {
  return !value.inventory_revision.empty() &&
      value.inventory_revision == current_revision;
}

}  // namespace surge
