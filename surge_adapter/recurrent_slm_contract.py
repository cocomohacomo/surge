"""Contracts for a SURGE-coupled recurrent SLM.

This module deliberately does not implement model inference. It defines the
stable boundary between an independently optimized SLM runtime and SURGE Core.
SURGE remains the authority for cognitive-state transitions and durable commits.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Protocol, Sequence


@dataclass(frozen=True)
class ModelCandidate:
    model_id: str
    role: str
    rationale: str
    license_note: str


MODEL_CANDIDATES: tuple[ModelCandidate, ...] = (
    ModelCandidate(
        "Qwen/Qwen3-1.7B-Base",
        "primary-recurrent-research",
        "Base-model candidate for shared-middle-block and latent-recurrence experiments.",
        "Verify the exact model-card license and revision before redistribution.",
    ),
    ModelCandidate(
        "LiquidAI/LFM2.5-1.2B-JP",
        "japanese-cpu-comparison",
        "Japanese-oriented CPU efficiency and task-quality comparison; not assumed to share the Qwen block topology.",
        "Verify the exact model-card license and revision before redistribution.",
    ),
    ModelCandidate(
        "Qwen/Qwen3-0.6B-Base",
        "small-kernel-baseline",
        "Small baseline for CPU kernels, quantization, and recurrent-overhead measurements.",
        "Verify the exact model-card license and revision before redistribution.",
    ),
)


@dataclass(frozen=True)
class RecurrentConfig:
    """Validated inference-time recurrence limits; no unbounded always-on loop."""

    min_depth: int = 1
    max_depth: int = 16
    initial_depth: int = 4
    shared_block_start: int = 8
    shared_block_end: int = 15
    convergence_epsilon: float = 1e-3
    stable_steps_required: int = 2
    verifier_required_for_early_exit: bool = True

    def __post_init__(self) -> None:
        if not (1 <= self.min_depth <= self.initial_depth <= self.max_depth <= 16):
            raise ValueError("RECURRENT_DEPTH_RANGE_INVALID")
        if not (0 <= self.shared_block_start <= self.shared_block_end):
            raise ValueError("SHARED_BLOCK_RANGE_INVALID")
        if not isfinite(self.convergence_epsilon) or self.convergence_epsilon <= 0:
            raise ValueError("CONVERGENCE_EPSILON_INVALID")
        if self.stable_steps_required < 1:
            raise ValueError("STABLE_STEPS_REQUIRED_INVALID")


@dataclass(frozen=True)
class CognitiveProjection:
    """Minimal, untrusted projection submitted to SURGE Core."""

    embedding: tuple[float, ...]
    source_digest: str
    model_id: str
    recurrence_step: int

    def __post_init__(self) -> None:
        if not self.embedding:
            raise ValueError("PROJECTION_EMPTY")
        if any(not isfinite(value) for value in self.embedding):
            raise ValueError("PROJECTION_NONFINITE")
        if not self.source_digest or not self.model_id:
            raise ValueError("PROJECTION_PROVENANCE_MISSING")
        if self.recurrence_step < 1:
            raise ValueError("RECURRENCE_STEP_INVALID")


@dataclass(frozen=True)
class CognitiveFeedback:
    """Opaque Core result; membership/affinity is not a truth probability."""

    state_version: int
    feedback_vector: tuple[float, ...]
    decision_ref: str | None = None

    def __post_init__(self) -> None:
        if self.state_version < 0:
            raise ValueError("CORE_STATE_VERSION_INVALID")
        if any(not isfinite(value) for value in self.feedback_vector):
            raise ValueError("FEEDBACK_NONFINITE")


class RecurrentModelRuntime(Protocol):
    """Backend-specific model implementation (e.g. Transformers/ONNX/native)."""

    def initialize(self, input_text: str) -> object: ...

    def recurrent_step(
        self, latent_state: object, input_text: str, feedback: CognitiveFeedback | None
    ) -> object: ...

    def project_for_surge(
        self, latent_state: object, *, source_digest: str, recurrence_step: int
    ) -> CognitiveProjection: ...

    def decode(self, latent_state: object) -> str: ...

    def convergence_delta(self, previous_state: object, current_state: object) -> float: ...


class SurgeCognitivePort(Protocol):
    """Narrow port to existing SURGE Core; Projector remains a minimal projector."""

    @property
    def state_version(self) -> int: ...

    def apply_cognitive_projection(self, projection: CognitiveProjection) -> CognitiveFeedback: ...


def should_halt(
    *,
    config: RecurrentConfig,
    depth: int,
    stable_steps: int,
    delta: float,
    verifier_passed: bool,
) -> bool:
    """Bounded halt policy. Core membership is intentionally not a halt score."""
    if depth >= config.max_depth:
        return True
    if depth < config.min_depth or stable_steps < config.stable_steps_required:
        return False
    if not isfinite(delta) or delta < 0:
        return False
    if delta > config.convergence_epsilon:
        return False
    return verifier_passed or not config.verifier_required_for_early_exit
