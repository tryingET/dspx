---
summary: "Static readiness, technical supportability, and routing-owner handoff criteria for a separately identified, pickle-free voice-turn successor (AK8370)."
read_when:
  - "Before authorizing regeneration, rebinding, or a successor for the six sealed historical voice-turn brains."
  - "Before designing a pickle-free GEPA candidate materialization contract in DSPx."
type: "reference"
---

# Voice-turn pickle-free successor readiness and routing-owner handoff (AK8370)

## Disposition and boundary

**Final disposition (2026-12-10): AK8370 completed / superseded by architectural cutover (AK evidence `25329`, `25373`).**

- Hardware voice-turn no longer routes through LACP or DSPx: `softwareco/infra/workstation` replaced the 4-layer `LACP → DSPx → Soma` chain with direct Soma calls (`269901b5d`), OpenDeck has been quiesced and replaced by **`soomfon-control`** (`softwareco/owned/soomfon-control`, sole HID owner of `n3-8730DB780521`), and `local-ai-control-plane` (`LACP`) is archived read-only (`55b6d2b`, tag `archive/2026-12-lacp-final`).
- DSPx now operates as an offline DSPy workbench on **DSPy 3.5.0 + native `lm15` + Soma** (`1e3bacb0`, `7b582a33`, `d6db5ef2`). Future pickle-free GEPA state/materializer work is tracked separately in **AK10193**.
- The analysis below is retained as the historical readiness record explaining why the six 3.1.3 artifacts stay sealed and why pickle-backed GEPA remains compatibility-only.

### Sealed historical baseline (unchanged)

- All six historical DSPy 3.1.3 optimized candidates (`examples/voice_turn_brains/candidates/*/optimized/`) and the 469-entry AK4793 inventory (`examples/voice_turn_brains/README.md`, `manifest-index.json`, `ai-control-brains.json`) remain **sealed and unchanged**.
- Current Soma endpoint settings (`http://127.0.0.1:1200/v1`, `baseline-text`) live separately in [`docs/project/voice-turn-routing.md`](voice-turn-routing.md) (AK10103, commit `bfcdeec9`).
- Commit `3b208c64` adds the AK8370 materializer regression guard (`tests/test_program_refinement_gepa_candidate.py::test_materialized_gepa_candidate_passes_program_run_surface_safety`), verifying that the current GEPA materializer emits `path.read_bytes()` instead of the denied `path.open()` (`packages/dspx-core/src/dspx/services/program_refinement_gepa_candidate.py:102`). That fix prevents new materializations from failing the `path.open` surface-safety check, but it does **not** unblock the sealed historical candidates and does **not** eliminate pickle loading.
- Per `AGENTS.md` and `holdingco/governance-kernel/docs/core/definitions/generated-dspy-program-promotion-governance.md`, DSPx supplies empirical artifacts and static design only; it does not authorize routing changes, production activation, or inventory amendments.

## Why the six historical candidates remain blocked

Static inspection of all six `examples/voice_turn_brains/candidates/*/optimized/program.py` files confirms two independent blocks under current policy:

1. **Surface-safety denial (`path.open`):** Every historical optimized `program.py` calls `path.open('rb')` in `_sha256_file`, which `_verify_generated_program_surfaces_safety` (`packages/dspx-core/src/dspx/services/program_runtime_episode.py:147,715`) rejects (`method is not allowed: open`).
2. **Pickle-backed whole-program payload (`program.pkl`):** Every historical optimized `program.py` loads `gepa_optimizer_output/program.pkl` via `dspy.load(..., allow_pickle=True)` without a non-pickle alternative, and all twelve historical runtime outcomes remain pinned to DSPy `3.1.3`.

Neither policy weakening, trusted-root widening (`packages/dspx-core/src/dspx/security.py:247-283`), nor in-place edits to the sealed historical files is permitted.

## Technical supportability of a pickle-free successor

Whether a separately identified, pickle-free successor is technically supported today depends on which successor class the routing owner selects:

| Successor class | Supported today? | Public contract / evidence | Blocking gaps |
|---|---|---|---|
| **Option A:** Unoptimized (`program-gen`) or constraint-patched (`program-refine materialize-candidate`) successor | **Yes** | Emits pure Python (`program.py`, `module.py`, `signature.py`) + JSON receipts; zero `.pkl` files; passes `_verify_generated_program_surfaces_safety`; runs under `program-run` without `DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256`. Precedent: six offline DSPy 3.3.0 canaries under `examples/voice_turn_brains/canaries/dspy-3.3.0/` and AK8362's `simple/original` Soma run. | No GEPA prompt/demo optimization. Existing canaries are non-authoritative (`quality: not_evaluated`, `activation: false`, `routing_mutated: false`), and `soomfon-evaluation-contract.json` remains pending independent review / execution unauthorized. |
| **Option B:** GEPA-optimized pickle-free successor (`program-refine optimize-gepa` -> `materialize-gepa-candidate`) | **No** | Prior dispositions **AK-4798** ([`dspy-3-3-gepa-0-1-4-transition.md`](dspy-3-3-gepa-0-1-4-transition.md)) and **AK-4805** ([`dspy-3-3-gepa-0-1-4-materialization-disposition.md`](dspy-3-3-gepa-0-1-4-materialization-disposition.md)) classify GEPA whole-program output as `accepted_real_materialization_compatibility_only`, excluded from the trusted-local production matrix. | Two hard code blockers (below): optimizer save writes `program.pkl`, and candidate materializer emits `dspy.load(..., allow_pickle=True)`. |

### Exact code blockers for Option B (GEPA-optimized pickle-free successor)

1. **Optimizer persistence (`packages/dspx-core/src/dspx/services/optimize_service.py:686-687`):** `compiled.save(str(out_dir), save_program=True)` writes cloudpickle whole-program state (`program.pkl`).
2. **Candidate materializer (`packages/dspx-core/src/dspx/services/program_refinement_gepa_candidate.py:262-269`):** `build_program()` enforces `DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256` and calls `dspy.load(str(optimizer_output_path()), allow_pickle=True)`.

### Design requirements if Option B is chosen

A separate DSPx engineering task (before any voice-turn regeneration) must define and verify a **non-pickle GEPA state contract**:

- Extract and persist only schema-validated JSON state from the compiled GEPA module (predictor instructions, few-shot demos, and signature field metadata; zero `.pkl` payloads and zero executable objects).
- Materialize a pure-Python candidate that instantiates the base `program-gen` `dspy.Module` topology and applies the validated JSON prompt/demo state using only allowed surface-safety operations (`json.loads` / static literals). Avoid `dspy.load`, `allow_pickle=True`, `path.open`, and avoid `load_state`/`dump_state` if Soomfon snapshot-membrane compatibility is required (`packages/dspx-core/src/dspx/services/soomfon_evaluation_schema.py:24-25` denies `dump_state`, `load`, and `load_state`).
- Preserve hash-bound manifest/receipt provenance, `_verify_generated_program_surfaces_safety`, and executable local replay without `DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256`.

## Routing-owner handoff and sign-off criteria

- **Owning domain / judge:** The LACP `DspxBrain` / voice-turn routing owner (`ai-control voice-turn --brain dspx --dspx-config ...`) under SoftwareCo product/runtime governance.
- **Owner decisions required before any regeneration or rebinding:**
  1. **Historical seal:** Confirm that the six DSPy 3.1.3 optimized candidates and the AK4793 469-entry inventory remain permanently sealed.
  2. **Successor class:** Select **Option A** (unoptimized / constraint-patched `program-gen` successor — ready to execute once authorized) or **Option B** (pickle-free GEPA-optimized successor — gated behind a separate DSPx non-pickle GEPA contract task).
  3. **Binding surface:** Approve a **separately identified successor binding file** (recommended, leaving AK4793-frozen `examples/voice_turn_brains/ai-control-brains.json` and `manifest-index.json` untouched and pointing `ai-control --dspx-config` at the new successor binding) rather than mutating frozen historical paths.
  4. **Evaluation and rollout contract:** Specify the target Soma endpoint/model route (`docs/project/voice-turn-routing.md`), mandatory grounding/citation checks for `researched` and `deep-research`, domain quality acceptance criteria, and rollback trigger/owner per the governance-kernel production-activation packet.

## Exact AK8370 completion criteria

AK8370 may be closed (`ak task complete 8370`) only when all of the following are landed with recorded AK evidence:

1. Routing-owner decision is recorded in AK (successor class, binding path, acceptance criteria, and rollback owner).
2. If Option B is selected, the non-pickle GEPA state and materializer contract is implemented, reviewed, and verified offline with zero pickle loading and passing `_verify_generated_program_surfaces_safety` and replay checks.
3. Six separately identified, pickle-free successor candidates are materialized under a new successor root with fresh identities (`assembly_id`, `candidate_id`, `episode_id`, `receipt_bundle_id`), passing surface safety, offline receipt/replay verification, and owner-required domain/citation checks.
4. The separately identified successor routing binding is created (or owner-authorized binding updated) while all six historical 3.1.3 candidates, the AK4793 inventory checks, surface-safety policy, and trusted-root bounds remain unchanged and green.
5. Production activation / routing transition is authorized and recorded in AK by the owning domain.

## Next authorized step

Route this readiness brief to the SoftwareCo / LACP voice-turn routing owner to record the Option A vs Option B and successor-binding decision in AK. Do not regenerate candidates, mutate `ai-control-brains.json`, load historical pickles, or execute any of the six sealed candidates until that owner decision is recorded.
