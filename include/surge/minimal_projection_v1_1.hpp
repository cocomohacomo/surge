#pragma once

#include <cmath>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>
#include <algorithm>
#include <regex>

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
  InventoryRevisionMissing,
  InformationDigestInvalid,
  StaleInventoryRevision,
  UnknownTargetCluster
};

inline bool minimal_projection_v11_datetime_valid(const std::string& value) {
  static const std::regex pattern(
      R"(^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$)");
  if (!std::regex_match(value, pattern)) return false;
  const int month = std::stoi(value.substr(5, 2));
  const int day = std::stoi(value.substr(8, 2));
  const int hour = std::stoi(value.substr(11, 2));
  const int minute = std::stoi(value.substr(14, 2));
  const int second = std::stoi(value.substr(17, 2));
  if (month < 1 || month > 12 || hour > 23 || minute > 59 || second > 59) return false;
  const int year = std::stoi(value.substr(0, 4));
  const bool leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0;
  const int days[] = {31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  if (day < 1 || day > days[month - 1]) return false;
  const auto zone = value.find_last_of("Z+-");
  if (value[zone] != 'Z') {
    const int offset_hour = std::stoi(value.substr(zone + 1, 2));
    const int offset_minute = std::stoi(value.substr(zone + 4, 2));
    if (offset_hour > 23 || offset_minute > 59) return false;
  }
  return true;
}

inline bool minimal_projection_v11_digest_valid(const std::string& value) {
  static const std::regex pattern("^[a-f0-9]{64}$");
  return std::regex_match(value, pattern);
}

inline MinimalProjectionV11Error validate_minimal_projection_v11(
    const MinimalProjectionV11& value) {
  if (value.schema_version != "1.1.0")
    return MinimalProjectionV11Error::SchemaVersionInvalid;
  if (value.packet_id.empty() || value.idempotency_key.empty() ||
      value.source_id.empty() || !minimal_projection_v11_datetime_valid(value.observed_at))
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
  if (value.information_digest && !minimal_projection_v11_digest_valid(*value.information_digest))
    return MinimalProjectionV11Error::InformationDigestInvalid;
  return MinimalProjectionV11Error::None;
}

// Inventory freshness is a separate admission-time check, not schema
// validation. A caller must compare the opaque revision with its own inventory.
inline bool minimal_projection_inventory_is_current(
    const MinimalProjectionV11& value, const std::string& current_revision) {
  return !value.inventory_revision.empty() &&
      value.inventory_revision == current_revision;
}

// Immutable inventory view captured at the revision named by the envelope.
// The caller obtains this snapshot from the Core-owned graph/inventory layer.
struct MinimalProjectionInventoryV11 {
  std::string revision;
  std::vector<std::string> cluster_ids;

  bool contains_cluster(const std::string& id) const {
    return !id.empty() && std::find(cluster_ids.begin(), cluster_ids.end(), id) != cluster_ids.end();
  }
};

inline MinimalProjectionV11Error validate_minimal_projection_v11_against_inventory(
    const MinimalProjectionV11& value, const MinimalProjectionInventoryV11& inventory) {
  const auto base = validate_minimal_projection_v11(value);
  if (base != MinimalProjectionV11Error::None) return base;
  if (inventory.revision.empty() || value.inventory_revision != inventory.revision)
    return MinimalProjectionV11Error::StaleInventoryRevision;
  if (value.target_cluster && !inventory.contains_cluster(*value.target_cluster))
    return MinimalProjectionV11Error::UnknownTargetCluster;
  return MinimalProjectionV11Error::None;
}

}  // namespace surge
