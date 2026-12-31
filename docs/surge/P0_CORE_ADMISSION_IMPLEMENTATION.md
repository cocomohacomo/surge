# P0 Core Admission Vertical Slice

Status: implementation branch; CI and deep-review verification pending.

## Implemented in this branch

1. **Graph-derived signals**
   - `GraphDerivedCoreSignalProvider` derives signals from a complete detached `CognitionObservation`.
   - It records a SHA-256 digest over the graph state version, nodes and relations.
   - Novelty and recurrence use deterministic exact-content evidence. Focus, Interest and Question axes are marked known only when the corresponding graph state is observable. Missing axes remain UNKNOWN.
   - This is a deterministic baseline signal builder, not a semantic similarity model.

2. **Inventory revision and target validation**
   - Admission requires the envelope inventory revision to equal the observed graph state version.
   - A supplied target must exist and be a Cluster or ChaosCluster in that same observation.
   - Stale inventory and unknown target fail before mutation.

3. **Immutable decision journal record**
   - The coordinator records policy identity, signal provider identity/version, source graph digest, observed signal mask, classification, membership weight and association affinity.
   - Duplicate admission restores the previously committed decision from the journal rather than rerunning the evaluator.

4. **Atomic graph admission**
   - `ContextGraph::apply_with_events` adds immutable domain events to the same transaction as prepared graph events.
   - Information Entity, Contains membership, projection provenance and decision record commit together.
   - The graph is published in memory only after the journal commit succeeds.

5. **No-target handling**
   - A no-target projection creates a context/projection-scoped provisional Cluster, Information Entity and membership in the same transaction.
   - No semantic cluster is guessed from the input.

6. **Replay and idempotency**
   - Graph nodes and membership relations are restored by the existing graph journal replay.
   - Admission provenance and decision events are retained as journal events.
   - Exact retries are detected before stale-inventory validation and return the original decision record.
   - Conflicting reuse of a projection ID or idempotency key is rejected.

## CI defect found and corrected

The Recognition Quality workflow previously treated an empty attribute `evidence_spans` array as an evidence-integrity error, although the normative v1.0 Projector Output Contract explicitly permits this case when no defensible source span exists and requires it to be scored as unsupported. The runtime validator also incorrectly required evidence on abstentions, while the canonical schema and contract require only a non-empty abstention reason.

The validator now:
- accepts an empty attribute span array as structurally valid; semantic evaluation still counts the attribute as unsupported;
- accepts abstentions without evidence, while validating any spans they do provide;
- continues to reject missing evidence for relations and phenomena, and rejects malformed or mismatched spans.

Regression tests cover these distinctions. This corrects contract alignment; it does not weaken semantic recognition thresholds or claim that unsupported attributes are correct.

### Follow-up: aggregate gate evidence status

A subsequent run exposed a separate evidence-status wiring defect in `.github/workflows/dual-quality-gates.yml`: the Core job completed its CTest and full Python test steps successfully, but its final evidence writer still hard-coded `core_integrity_gate: NOT_RUN`. The aggregate gate correctly rejected that status. The final Core evidence writer now emits `PASS` only after those preceding test steps have succeeded (the job uses fail-fast shell execution, so a failed test cannot reach the writer).

The Recognition job is intentionally different. Its structured model matrix and evidence-integrity checks can pass, but the current corpus is explicitly marked `SEED_NOT_INDEPENDENT`; `evaluate_gold_corpus.py` therefore emits `recognition_quality_gate: NOT_RUN` because no independently adjudicated held-out corpus exists. This must not be relabeled PASS. The aggregate gate is expected to remain FAIL until a qualifying independent corpus is supplied and the semantic thresholds pass. This is a data/qualification prerequisite, not a CI wiring defect.

### Follow-up: remaining Recognition Quality failure

The latest run on the pre-fix HEAD `06c7d2f` showed a separate failure after the contract-alignment correction above. The model produced schema-valid JSON, but several evidence quotes were not substrings of their declared source (`quote_not_found`). In the failing contradiction case, both an attribute and a phenomenon used fabricated or mismatched quotes. The bounded retry repeated the problem. This is a Projector/model grounding failure, not a Core Integrity failure.

The retry path has been refactored to:
- pass deterministic resolver outcomes (including `quote_not_found` / `quote_ambiguous`) into the next attempt;
- instruct the model to remove the entire unsupported attribute/relation/phenomenon entry instead of inventing or composing a replacement quote;
- distinguish context and input source strings and restate the exact codepoint-offset invariant;
- align the base System prompt with the contract: evidence-free attributes remain explicitly unsupported, while relations and phenomena require valid evidence and abstentions do not;
- preserve strict evidence validation and semantic scoring. No invalid span is accepted or silently rewritten.

The evidence resolver now rejects a non-string/unhashable source identifier safely instead of raising a Python `TypeError`. Retry prompt newline encoding was also corrected so the retry guidance is separated from the preceding prompt text.

These changes are expected to improve retry behavior but do not establish a fix until a workflow on the new HEAD completes. The underlying 0.6B model's semantic extraction quality remains a separate limitation; the previous run showed zero attribute/relation F1 in its engineering seed metrics, so a green evidence gate alone must not be interpreted as recognition-quality success.

## Verification added

- Targeted C++ test covers target admission, stale revision rejection, no-target provisional admission, persisted Information/Membership, duplicate retry and graph restart replay.
- CMake registers the new test executable and CTest case.

## Explicit limitations / remaining P0 integration

- The new coordinator is currently a C++ API. Existing C API and Python adapter entry points have not yet been migrated to call this coordinator.
- The legacy `MinimalProjectionAdmission` remains available and is not yet removed or redirected. Until API migration is complete, it must not be described as the only production write path.
- Decision/provenance are journal events and survive ordinary journal replay. Snapshot compaction does not yet have a dedicated decision-record snapshot domain, so compaction-safe decision restoration remains open.
- The baseline signal builder uses exact-content recurrence/novelty and boolean graph-state indicators. It establishes ownership and UNKNOWN semantics, not high-quality semantic cognition.
- The current legacy envelope has no complete v1.1 metric profile. This slice validates distance against the existing normalized [0, 1] contract; full metric-profile provenance alignment remains a follow-up.
- CI has not yet run for this branch. No test-pass claim is made.

## Acceptance boundary

This branch implements the core C++ vertical slice, not full v1.1.1 conformance. P0 is complete only after CI passes and the remaining API/snapshot integration items above are either implemented or explicitly moved out of P0 by an updated normative plan.
