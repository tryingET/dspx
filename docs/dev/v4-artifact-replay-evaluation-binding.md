---
summary: "V4 boundary note binding DSPx/DSPy as canonical local artifact, replay, and evaluation authority while keeping AK-visible bindings projection-only (AK224)."
read_when:
  - "Reconciling DSPx artifact, replay, and evaluation ownership against Agent Kernel (AK) projections for the bounded V4 slice."
  - "Before adding AK-visible export, evidence, or replay bindings in DSPx."
type: "reference"
---

# V4 Artifact, Replay, and Evaluation Binding Note (AK224)

## 1. Authority Split for the Bounded V4 Slice

This note records the coordination-only boundary for `decision_id=4` (`task_key=artifact_replay_evaluation_boundary_note`, AK224; not a second decision-gating loop).

| Concern | Canonical Authority | Projection / Non-Authority Surface |
|---|---|---|
| Generated artifacts, manifests, and candidate assemblies | **DSPx / DSPy** (`packages/dspx-core`) | AK task result JSON, AK evidence summaries, checked-in direction docs |
| Local deterministic replay and receipt closure (`*.meta.json`, `receipt_version: "v2"`) | **DSPx** (`dspx.run_receipts`, `dspx run replay --check-only`) | Optional MLflow observability (`MLFLOW_ENABLE=0` remains valid) |
| Local empirical evaluation, Oracle readability, comparisons, and jury sidecars | **DSPx** (local sidecars + `program-quality-provenance-v2` / `output-bound-jury-eligibility-v1`) | AK-visible preflight packets (`program-external-authority-export-preflight-v1`) |
| Work items, task claims, decisions, and canonical approval/activation state | **Agent Kernel (`ak`)** and owning governance bodies | DSPx promotion shells (`not_promoted`), local plans (`allowed_for_apply: false`) |

## 2. Canonical DSPx / DSPy Surfaces

Per [ARCHITECTURE.md](../ARCHITECTURE.md) and [RUN_REPLAY_EXPLAIN.md](../RUN_REPLAY_EXPLAIN.md):

1. **Artifact and manifest ownership:** `packages/dspx-core` owns provider/runtime contracts, policy, replay/explain receipts, and generation/optimization services (`apps/* -> packages/dspx-core`, never reverse). `dspx.services.artifact_boundary` validates exact schema versions, confined local paths, SHA-256 freshness, and fail-closed `non_authority` / `effect` flags.
2. **Local deterministic replay:** Run receipts (`<output>.meta.json`, `receipt_version: "v2"`, centralized in `packages/dspx-core/src/dspx/run_receipts.py`) and manifests are the sole source of truth for replay. `dspx run replay --from <receipt> --check-only` verifies receipt schema, output artifact hashes, manifest-bound `candidate_assembly.surfaces` closure (rejecting path escape, symlinks, missing files, and hash drift), and cache linkage without requiring MLflow or live provider availability.
3. **Evaluation and behavioral evidence:** Example/dataset evaluation harnesses (`eval_examples.py`, `eval_behavior.py`, `behavior_episode.json`), Oracle evidence indexing, refinement proposals, candidate comparisons, and jury results are local empirical evidence only. Materialization/replay success and behavioral quality remain strictly separate axes.

## 3. AK-Visible Bindings Are Projection-Only

Any binding surfaced from DSPx toward Agent Kernel (AK) for the V4 slice is strictly **projection-only**:

- `adapters authority agent-kernel-export-preflight` (`program-external-authority-export-preflight-v1`) emits a local preflight packet with input hashes, deterministic export ID, and planned `ak_task_evidence_attachment` payload while preserving `ready_for_future_apply: false`, zero AK calls, and zero external mutations.
- AK evidence records (`ak evidence record`) store pointers, digests, and bounded summaries of DSPx artifacts; they do not replace local DSPx manifests/receipts as the replay substrate, and conversely DSPx artifacts never grant promotion, activation, or governance authority.
- Re-running or re-projecting AK bindings must never mutate source manifests, candidate files, receipts, or historical evaluation sidecars.

## 4. Non-Authority Guardrails

- This note is `mode=coordination_only` under Decision 4; it introduces no new gate, no runtime mutation, no external apply path, and no automatic promotion or activation authority.
- Generated-program production activation remains governed outside DSPx by the owning domain and governance-kernel promotion contract.
