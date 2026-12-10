---
summary: "Receiver-side leakage-resistant holdout, immutable case identity, paired scoring protocol, and producer handoff blockers for the learning-loop v3 skill export (AK10136)."
read_when:
  - "Before running or reviewing receiver-side DSPx evaluation for the learning-loop v3 skill export."
  - "Before preparing an owner-supplied train/validation/holdout handoff from Core/learning-loop to DSPx."
type: "reference"
---

# Learning-Loop v3 Skill Export: Receiver-Side Paired Evaluation Protocol (AK10136)

## 1. Disposition and Verified Baseline

**Disposition:** `blocked_awaiting_producer_inputs_and_authorization`.

AK10096 (AK evidence `25228`, `25229`) verified **local stub interface compatibility only** for the unmodified producer export `/scratch/ai-society-scratch/px6/lernsystem/scope-q-dspx-export-v3`:

- `program-intent-v2.yaml` SHA-256: `50b2695f696caa9c1581ae44eedf96f0885d91432733d51549d83670fadca536`
- `examples.json` SHA-256: `524f701aa4d87e6840e7a5872049d44169a66ba95462930ce52020b6f535f3af`
- AK10096 refinement sidecar SHA-256: `000f6a943f7ce1655bda1f0f2a7a9cd2737b9f20bf0fc1d8ecdab1336bf12b60`
- Observed AK10096 outcome: `student=stub/echo`, `reflection=stub/echo`, `train_examples_count=1`, `validation_examples_count=1`, `held_out_validation=false`, `source_behavior=0/1 failed`, `best_validation_score=0.0`, `sidecar_status=degraded`, `refinement_candidate=null`, 7 metric calls on iteration-boundary threshold 2, no candidate materialization, no unpickling, no promotion.

Stub scores verify mechanical contract consumption only and **never** establish skill quality, behavioral improvement, or promotion readiness.

## 2. Active Blockers (No Inference or Quality Claim Permitted)

1. **Producer peer unreachable:** `#agy:fb164974-d369-45f3-9271-690fa978301b` is not a live enabled Mycel peer (`address_refused`), and no live peer is active in `core/agent-scripts` or `lernsystem`.
2. **No independent genuinely labeled holdout dataset:** The documented v3 export contains a single inline row (`examples.json`) reused for both train and validation. Its four embedded prompts (`trigger-unanswered-threads`, `trigger-why-trace`, `nearmiss-git-log`, `nearmiss-python-json`) duplicate `scope-q-ab-cases.json`. No separate `train.jsonl`, `validation.jsonl`, or sealed `holdout.jsonl` exist.
3. **No safe executable refined candidate:** AK10096 produced `refinement_candidate: null`. In addition, current DSPx GEPA candidate materialization emits pickle-backed whole-program state (`dspy.load(..., allow_pickle=True)` gated by `DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256`), whereas generated/external pickle loading is disallowed for this evaluation lane. Paired execution requires a safe, non-pickle executable candidate contract (or a separately reviewed and authorized candidate artifact).
4. **No substantive model evaluation authorization:** Live/substantive providers remain unauthorized (DSPx T2 typed-cutover is stub-only). Mechanical offline verification may run under `DSPX_PROVIDER=stub` once authorized inputs and a safe candidate exist; any substantive model evaluation requires separate explicit authorization.

## 3. Leakage-Resistant Split Contract

When the producer supplies genuinely labeled cases, DSPx requires a three-way disjoint split frozen before any refinement run:

| Split file | Purpose | Visible to GEPA / refinement? | Labels visible to refinement? |
|---|---|---|---|
| `splits/train.jsonl` | Optimizer training examples | Yes (`--train`) | Yes (training targets only) |
| `splits/validation.jsonl` | Optimizer iteration-boundary validation | Yes (`--validation`) | Yes (validation metric only) |
| `splits/holdout.jsonl` | Sealed receiver-side paired evaluation | **Never** | **Never** |

Hard anti-leakage invariants (fail closed on violation):

1. **Identity disjointness:** `case_id(train) ∩ case_id(validation) = ∅`, `case_id(train) ∩ case_id(holdout) = ∅`, and `case_id(validation) ∩ case_id(holdout) = ∅`.
2. **Content disjointness:** Canonical SHA-256 of normalized `inputs` (`input_sha256`) must be pairwise disjoint across all three splits (no recycled or duplicated training rows).
3. **Group disjointness:** Cases sharing a `scenario_group_id` (paraphrases, prompt-template siblings, or shared fixture families) must reside in exactly one split.
4. **Holdout label isolation:** `holdout.jsonl` and its expected assertions/labels must never be passed to `program-gen`, `program-refine optimize-gepa`, or any reflection/optimizer prompt.
5. **Data provenance and privacy:** Owner-supplied, genuinely labeled cases only. No invented or synthetic labels, no recycled training rows, no patient/user/private data, and no extraction from private session histories.

## 4. Immutable Case Identity and Dataset Manifest Schema

Each JSONL row in `train.jsonl`, `validation.jsonl`, and `holdout.jsonl` must declare:

- `case_id`: immutable ASCII identifier (e.g. `scope-q-v3-holdout-001`), never reassigned after publication.
- `split`: frozen split tag (`"train"`, `"validation"`, or `"holdout"`).
- `scenario_group_id`: grouping key enforcing cross-split paraphrase/fixture isolation.
- `kind`: `"trigger"` | `"near_miss"` | `"negative_boundary"`.
- `inputs`: exact `program-intent-v2` input object (`operator_request`, `target_harness`, `repo_context`, `positive_trigger_examples`, `negative_trigger_examples`).
- `outputs`: declared label fields (`skill_markdown`, `quality_report`) for train/validation, or predeclared holdout ground-truth assertions (`must_contain`, `must_not_contain`, structural checks) for holdout.
- `input_sha256`: SHA-256 hex digest of canonical JSON (`sort_keys=True`, UTF-8) of `inputs`.
- `label_provenance`: `{ "source": "owner_supplied_verified", "curator": "<owner>", "verified_at": "<RFC3339>", "pii_screened": true }`.

A companion `dataset_manifest.json` must pin:

- `schema_version`: `"learning-loop-eval-dataset-v1"`
- `export_ref`: producer export directory + SHA-256 of `program-intent-v2.yaml`
- `splits`: per-split relative path, row count, and file SHA-256
- `disjointness_verified`: `true` (checked on `case_id`, `input_sha256`, and `scenario_group_id`)
- `authorization`: explicit owner statement authorizing local offline DSPx evaluation (and separately stating whether substantive model evaluation is authorized or denied).

## 5. Identical Predeclared Paired Scoring Protocol (Original vs Candidate)

Original (baseline `scope-q` program/skill assembly) and Candidate (safe non-pickle refined assembly) must be scored on the **exact same sealed `holdout.jsonl`**, in identical deterministic `case_id` order, under identical runtime settings, scorer version, and output schema.

Predeclared paired metrics (frozen prior to viewing holdout outputs):

1. **Structural contract conformance (offline, deterministic):**
   - Valid YAML frontmatter (quoted `description` when colons appear).
   - Raw `SKILL.md` without outer markdown code fences.
   - Required boundary and exit-code documentation preserved.
2. **Trigger precision (`kind == "trigger"`):** exact pass/fail per `case_id` against predeclared `must_contain` and `must_not_contain` assertions.
3. **Near-miss restraint (`kind == "near_miss"`):** exact pass/fail per `case_id` confirming no false trigger (`must_not_contain` respected).
4. **Paired outcome contingency table (per `case_id`):**
   - `both_pass`, `both_fail`, `candidate_only_pass`, `original_only_pass`, and paired net delta (`candidate_only_pass - original_only_pass`) with exact McNemar two-sided p-value when `candidate_only_pass + original_only_pass > 0`.
5. **Startup token-tax delta:** exact UTF-8 byte length delta (`candidate_bytes - original_bytes`) of `skill_markdown`.

DSPx CLI seam (once inputs and safe candidate exist):

```bash
# 1. Refinement consumes train + validation ONLY (never holdout)
dspx program-refine optimize-gepa \
  --manifest <source>/manifest.json \
  --train <bundle>/splits/train.jsonl \
  --validation <bundle>/splits/validation.jsonl \
  --outdir <run>/optimizer \
  --result-out <run>/refinement-sidecar.json \
  --json

# 2. Paired comparison (non-authoritative local sidecar)
dspx program-refine compare-candidates \
  --source-manifest <orig>/manifest.json \
  --candidate-manifest <cand>/manifest.json \
  --source-runtime-episode <orig>/holdout-runtime-episode.json \
  --candidate-runtime-episode <cand>/holdout-runtime-episode.json \
  --out <run>/paired-comparison.json \
  --json
```

Provider separation rule: `DSPX_PROVIDER=stub` runs verify mechanical pipeline, hash binding, and schema conformance only (`provider_evidence_kind=stub`). Any substantive model scoring requires separate written authorization and must never be conflated with stub scores.

## 6. Producer Handoff Request (Actionable Unblock Checklist)

To unblock AK10136, the Core / learning-loop owner must supply a read-only handoff bundle containing:

1. `splits/train.jsonl`, `splits/validation.jsonl`, and `splits/holdout.jsonl` with immutable `case_id`, `scenario_group_id`, `input_sha256`, and `label_provenance` (`pii_screened: true`, no synthetic/recycled labels, no private session history).
2. `dataset_manifest.json` pinning all split SHA-256 digests, disjointness assertions, and explicit local evaluation authorization.
3. Confirmation of the safe non-pickle candidate artifact contract to compare against the original assembly.
4. Explicit disposition on substantive model evaluation (`denied_stub_only` vs separately authorized provider/budget).

## 7. Non-Authority and Governance Boundary

- `core/agent-scripts` remains read-only from DSPx.
- DSPx evaluation sidecars and paired scorecards are local empirical evidence only: no automatic winner selection, no automatic promotion, no external authority mutation.
- Any skill or generated-program activation remains governed by `eval-skill-ab + learning-authorize` and the governance-kernel generated-program promotion boundary.
