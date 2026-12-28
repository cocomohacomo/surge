"""Canonical v1.1.0 Minimal Projection envelope adapter.

The legacy v0.1 adapter remains available for compatibility. New admission
integrations should use this module so the semantic payload and operational
envelope are validated together against the normative v1.1 JSON Schema.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import math
from typing import Any, Collection, Mapping


from surge_adapter._paths import schema_path

SCHEMA_PATH = schema_path("surge-v1.1-projection.schema.json")


class MinimalProjectionV11Rejected(ValueError):
    """A v1.1 Minimal Projection envelope violates its canonical contract."""


@dataclass(frozen=True)
class ProjectorMetricProfile:
    projector_id: str
    projector_version: str
    metric_id: str
    metric_version: str
    direction: str
    scale: str
    normalization_id: str


@dataclass(frozen=True)
class MinimalProjectionV11:
    schema_version: str
    packet_id: str
    idempotency_key: str
    source_id: str
    observed_at: str
    information: str
    target_cluster: str | None
    distance: float | None
    projector_profile: ProjectorMetricProfile
    inventory_revision: str
    source_sequence: int | None = None
    information_digest: str | None = None


class MinimalProjectionV11Adapter:
    """Validate v1.1 envelopes without classifying or mutating Core state."""

    def __init__(self, schema_path: str | Path = SCHEMA_PATH):
        schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
        from jsonschema import Draft202012Validator, FormatChecker  # 6 MiB that memory alone never needs
        Draft202012Validator.check_schema(schema)
        format_checker = FormatChecker()
        # jsonschema silently skips date-time checks without this dependency.
        if "date-time" not in format_checker.checkers:
            raise RuntimeError(
                "date-time validation unavailable; install rfc3339-validator"
            )
        self._validator = Draft202012Validator(
            schema, format_checker=format_checker
        )

    def validate(self, value: Mapping[str, Any]) -> MinimalProjectionV11:
        if not isinstance(value, Mapping):
            raise MinimalProjectionV11Rejected("ENVELOPE_MUST_BE_OBJECT")
        payload = dict(value)
        errors = sorted(
            self._validator.iter_errors(payload),
            key=lambda error: (list(map(str, error.absolute_path)), error.message),
        )
        if errors:
            error = errors[0]
            path = "/".join(map(str, error.absolute_path)) or "$"
            raise MinimalProjectionV11Rejected(
                f"SCHEMA_INVALID:{path}:{error.message}"
            )

        information = payload["information"]
        if not information.strip():
            raise MinimalProjectionV11Rejected("INFORMATION_MUST_NOT_BE_BLANK")

        target = payload["target_cluster"]
        distance = payload["distance"]
        if target is None:
            if distance is not None:
                raise MinimalProjectionV11Rejected(
                    "DISTANCE_MUST_BE_NULL_WITHOUT_TARGET"
                )
        else:
            if not target.strip():
                raise MinimalProjectionV11Rejected(
                    "TARGET_CLUSTER_MUST_BE_NONEMPTY_OR_NULL"
                )
            if isinstance(distance, bool) or not isinstance(distance, (int, float)):
                raise MinimalProjectionV11Rejected("DISTANCE_MUST_BE_NUMBER")
            if not math.isfinite(distance):
                raise MinimalProjectionV11Rejected("DISTANCE_MUST_BE_FINITE")

        profile = ProjectorMetricProfile(**payload["projector_profile"])
        return MinimalProjectionV11(
            schema_version=payload["schema_version"],
            packet_id=payload["packet_id"],
            idempotency_key=payload["idempotency_key"],
            source_id=payload["source_id"],
            observed_at=payload["observed_at"],
            information=information,
            target_cluster=target,
            distance=None if distance is None else float(distance),
            projector_profile=profile,
            inventory_revision=payload["inventory_revision"],
            source_sequence=payload.get("source_sequence"),
            information_digest=payload.get("information_digest"),
        )

    def validate_against_inventory(
        self,
        value: Mapping[str, Any],
        *,
        current_inventory_revision: str,
        cluster_ids: Collection[str],
    ) -> MinimalProjectionV11:
        """Validate the envelope against one immutable Core inventory snapshot."""
        projection = self.validate(value)
        if (
            not current_inventory_revision
            or projection.inventory_revision != current_inventory_revision
        ):
            raise MinimalProjectionV11Rejected("STALE_INVENTORY_REVISION")
        if (
            projection.target_cluster is not None
            and projection.target_cluster not in cluster_ids
        ):
            raise MinimalProjectionV11Rejected("UNKNOWN_TARGET_CLUSTER")
        return projection
