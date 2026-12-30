# SURGE Cognitive Recurrent SLM v0.1

## Status and scope

This increment establishes the model-selection record and the adapter contract.
It does **not** claim that SURGE itself performs token generation, that a
recurrent model has already been trained, or that a small model matches a
frontier model. The SLM runtime is a replaceable peer component. SURGE Core
remains the cognitive-state authority.

## Model selection

| Role | Candidate | Decision |
|---|---|---|
| Primary recurrence research | `Qwen/Qwen3-1.7B-Base` | First implementation target for shared-middle-block experiments |
| Japanese / CPU comparison | `LiquidAI/LFM2.5-1.2B-JP` | Independent comparison, not assumed to have the same Transformer topology |
| Kernel / overhead baseline | `Qwen/Qwen3-0.6B-Base` | Small-model baseline for CPU and recurrence overhead |

These are candidates, not immutable dependencies. Before downloading,
fine-tuning, redistribution, or bundling, pin a model revision and verify its
current model card, license, tokenizer, architecture, and supported runtime.
Do not bundle weights in the SURGE repository.

## Architecture

1. A model runtime performs text understanding and latent-state updates.
2. A configurable shared middle block is repeatedly invoked. Initial
   experiments use a 4-8 layer block, with a maximum recurrence depth of 16.
   These are experiment bounds, not established optima.
3. A History State stores bounded information from earlier recurrence steps.
4. An adapter emits a minimal, provenance-carrying projection to SURGE.
5. SURGE Core performs cognitive-state transitions and returns a typed,
   versioned feedback value.
6. The model runtime incorporates feedback in the next recurrent step.
7. A separate verifier evaluates task-level correctness, contradictions,
   constraints, negation, and evidence. SURGE membership/affinity is never
   interpreted as a truth probability or model confidence.
8. A bounded halt policy stops on verified convergence or at maximum depth.

Conceptual update:

```text
h0 = model.initialize(input)
for t in [1, max_depth]:
    h_next = model.recurrent_step(h, input, core_feedback)
    projection = adapter.project(h_next, provenance, t)
    core_feedback = SURGE.Core.apply(projection)
    verifier = verify(h_next, task, evidence)
    halt = bounded_halt(delta(h, h_next), verifier, t)
    h = h_next
    if halt: break
answer = model.decode(h)
```

The Python contract in `surge_adapter/recurrent_slm_contract.py` specifies
candidate metadata, bounded configuration, projection/feedback types, runtime
ports, and the halt predicate. It intentionally contains no fake model
inference or simulated Core decisions.

## Authority and persistence invariants

- The Projector only produces the minimal projection required by its existing
  contract. It does not choose cognitive decisions.
- SURGE Core alone owns cognitive-state transitions and durable journal writes.
- The model runtime has no journal credentials and cannot commit graph changes.
- Membership weight, similarity, or distance is not a truth probability.
- Model confidence and verifier scores remain separate, calibrated values.
- Recurrent iterations do not append durable journal events. Only accepted,
  explicit Core operations may be committed, with provenance and idempotency.
- A stale Core state version must be rejected/retried, never silently applied.
- Model/provider output is untrusted input and must pass existing validation
  and admission gates before it can affect semantic state.

## Training and evaluation plan

### Staged implementation

- P0: adapter contracts, deterministic tests, model manifest and reproducible
  benchmark protocol.
- P1: Qwen3-1.7B-Base inference prototype with a shared middle block and
  bounded latent recurrence.
- P2: Core feedback adapter and state-version conflict handling.
- P3: history-state injection, verifier interface, and dynamic halt policy.
- P4: distillation and mixed-depth training; do not train the Core as part of
  the model's backpropagation path in the first iteration.
- P5: native CPU runtime, quantization, kernel fusion, ISA dispatch, and
  multithreaded benchmarking.

### Required ablations

A. Original model, ordinary forward pass.
B. Recurrent model without SURGE.
C. B plus history-state injection.
D. C plus SURGE feedback.
E. D plus verifier-guided stopping/training.

Report both equal-token/compute and equal-wall-clock comparisons. Include
quality, exact-match/task success, contradiction and negation accuracy,
calibration, tokens/s, time-to-first-token, per-step latency, peak RSS,
energy where available, and recurrence depth distribution. A claimed SURGE
gain is valid only if D outperforms C under matched conditions.

### CPU implementation direction

Keep the first reference backend portable. Add native C++ kernels only after
profiling identifies hot spots. Use runtime ISA dispatch (baseline scalar,
AVX2/FMA where available, later optional paths); never compile the baseline
binary assuming AVX-512. Benchmark INT8 and INT4 separately because unpacking
and conversion can erase bandwidth gains. Keep recurrent state precision
separate from weight precision. Use a persistent worker pool and avoid
parallelizing dependent recurrence steps.

## Acceptance criteria for this increment

- Candidate model roles are explicit and weights are not vendored.
- Recurrence depth is bounded and validated.
- Projection provenance and finite numeric values are validated.
- Core feedback is typed and versioned.
- Halt logic does not use SURGE membership as truth confidence.
- Existing SURGE C ABI and Core/Projector authority boundaries are unchanged.

## Deferred / not claimed

No model weights, tokenizer, training corpus, live provider, trained verifier,
native inference engine, or performance result is included in this increment.
