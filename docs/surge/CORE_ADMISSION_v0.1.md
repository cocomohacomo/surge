# SURGE Core Admission v0.1 implementation slice

**Status:** Decision API and UNKNOWN-aware Cognitive Bias evaluator implemented. Graph admission transaction and replay are not yet connected.

## Ownership

The Core Admission decision stage consumes the minimal projection (information, optional nearest-cluster proposal, distance) plus a read-only graph observation. A Core-owned signal provider derives internal cognition signals. The external projection is never allowed to set cognitive class or membership weight.

The decision result is immutable output of this stage and records:
- projection ID and optional target;
- Cognitive Bias class and computed membership weight;
- policy ID/version;
- signal provider identity/version and graph-state digest;
- observed-signal mask.

## UNKNOWN semantics

The five internal signal axes (Focus, Interest, Question Pressure, Novelty, Recurrence) use a known-bit mask. A value is validated and evaluated only when its bit is present. Missing axes are excluded from the denominator, rather than treated as numeric zero. If every axis is unknown and no target association exists, the result is accepted for safe routing but classified UNRESOLVED with zero weight and `defer_to_unresolved=true`. This is a defer decision, not a negative cognition observation.

## Metric profile

The signal provider supplies the declared metric profile, allowing normalized association to use the correct direction and bounds. The evaluator validates finite values and profile bounds. The Core does not compare scores across profiles.

## Not yet complete

This slice is not autonomous graph admission. The next work must:
1. derive signals from ContextGraph state without caller-supplied semantic decisions;
2. convert Core decisions to membership or provisional ChaosCluster membership;
3. atomically commit projection, decision trace, graph nodes/relations and idempotency;
4. replay the immutable decision without re-evaluation;
5. E2E-test known, unknown, retry, crash/recovery and legacy projector isolation.
