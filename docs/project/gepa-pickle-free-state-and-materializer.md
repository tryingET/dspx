---
summary: "Contract and architecture for pickle-free GEPA JSON state persistence (`dspx-gepa-state-v1`) and pure-Python candidate materialization replacing `save_program=True` / `allow_pickle=True` (AK10193)."
read_when:
  - "Before changing GEPA optimizer output persistence, candidate materialization, or trusted-local admission."
  - "Before inspecting how DSPx eliminates cloudpickle/dspy.load from GEPA workflows while keeping sealed historical artifacts untouched."
type: "reference"
---

# Pickle-Free GEPA State Persistence and Pure-Python Candidate Materializer (AK10193)

## Purpose and authority boundary

AK10193 replaces DSPy's cloudpickle whole-program persistence (`compiled.save(..., save_program=True)` writing `program.pkl`) and pickle-backed candidate loading (`dspy.load(..., allow_pickle=True)` gated on `DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256`) with a schema-validated JSON state contract (`dspx-gepa-state-v1`) and a pure-Python candidate materializer.

Authority and locality boundaries remain unchanged:

- DSPx produces local empirical optimizer artifacts, materialized candidates, and receipts only.
- Materialization never auto-promotes winners, mutates external authority, or replaces AK/governance decisions (`holdingco/governance-kernel/docs/core/definitions/generated-dspy-program-promotion-governance.md`).
- The six sealed historical DSPy 3.1.3 voice-turn candidates (`examples/voice_turn_brains/candidates/*/optimized/`) and AK4793 inventory remain permanently sealed and untouched.
- Core/GEPA dependency sources (`dspy`, `gepa`) are never modified.

## 1. Optimizer state persistence contract (`dspx-gepa-state-v1`)

Implemented in:

- [`packages/dspx-core/src/dspx/services/optimize_gepa_state_schema.py`](../../packages/dspx-core/src/dspx/services/optimize_gepa_state_schema.py)
- [`packages/dspx-core/src/dspx/services/optimize_gepa_state.py`](../../packages/dspx-core/src/dspx/services/optimize_gepa_state.py)
- [`packages/dspx-core/src/dspx/services/optimize_service.py`](../../packages/dspx-core/src/dspx/services/optimize_service.py)

When `run_gepa_optimize` finishes compilation, it persists:

1. **`gepa_state.json`** — closed-schema UTF-8 JSON containing only declarative data:
   - `schema_version`: `"dspx-gepa-state-v1"`
   - `serialization`: `"json_only_no_pickle"`
   - `dspy_version`, `gepa_version`
   - `io`: `{"inputs": [...], "outputs": [...]}`
   - `predictors`: deterministically sorted list of named predictors from `compiled.named_predictors()`, each carrying:
     - `name`: predictor path (`str`)
     - `instructions`: optimized signature instruction text (`str`)
     - `fields`: ordered signature field metadata (`name`, `field_type` in `{"input", "output"}`, `prefix`, `desc`)
     - `demos`: JSON-primitive few-shot records (`{"values": {...}, "input_keys": [...]}`)
2. **`metadata.json`** — dependency versions (`python`, `dspy`, `gepa`, `dspx`), `serialization: "json_only_no_pickle"`, `state_schema_version`, `state_file`, and `state_sha256`.
3. **`source/<program>.py`** — observational copy of the trusted source program.
4. **`manifest.json`** — preserves the exact top-level manifest contract required by `program_foundry_gepa_execution.py` while recording `persistence_format`, `serialization`, and `state_artifact` inside `manifest["gepa"]` and hash-binding all payload files in `manifest["output_payload"]`.

Zero `.pkl`, `.pickle`, or `.dill` artifacts are written.

### Fail-closed persistence and loading guarantees

- **Dynamic code rejection:** `extract_gepa_state` rejects any `dspy.Flex` submodule so dynamic executable Python code cannot enter JSON state.
- **Strict JSON data bounds:** `validate_gepa_state` enforces exact closed key sets, finite numbers (rejecting `NaN`/`Inf`), maximum file size (2 MiB), predictor/field/demo counts, string lengths, and nesting depth, rejecting arbitrary Python objects or callables.
- **Pickle prohibition:** `save_gepa_state`, `load_gepa_state`, `load_gepa_program`, and `materialize_gepa_refinement_candidate` refuse any optimizer directory containing `.pkl`, `.pickle`, or `.dill` files (including mixed-smuggling attempts) or symlinks.
- **Trusted-source reconstruction:** `load_gepa_program(out_dir)` verifies the manifest payload inventory, state SHA-256, trusted program root (`DSPX_TRUSTED_PROGRAM_ROOTS`), and source program SHA-256 before importing the base source module and applying the validated state.
- **Foundry closure compatibility:** `program_foundry_closure_gepa.optimizer` accepts pure pickle-free payloads (`{"gepa_state.json", "metadata.json"}` with zero pickle-family files) while preserving read-only hash verification of historical sealed `program.pkl` closure bundles without unpickling.

## 2. Pure-Python candidate materializer

Implemented in:

- [`packages/dspx-core/src/dspx/services/optimize_gepa_materializer.py`](../../packages/dspx-core/src/dspx/services/optimize_gepa_materializer.py)
- [`packages/dspx-core/src/dspx/services/program_refinement_gepa_candidate.py`](../../packages/dspx-core/src/dspx/services/program_refinement_gepa_candidate.py)

`program-refine materialize-gepa-candidate` (`materialize_gepa_refinement_candidate`) now renders `program.py` via `render_pickle_free_gepa_program_code` (`renderer = "gepa_pickle_free_state_materializer"`):

- Instantiates the base `program-gen` `dspy.Module` topology (both single-module `build_module_student()` and explicit pipeline topology classes) without calling `dspy.load`, `allow_pickle=True`, `load_state`, `dump_state`, or `path.open`.
- Embeds the validated predictor state as a literal top-level constant (`GEPA_OPTIMIZED_STATE`) and applies instructions, field metadata (`prefix`/`desc`), and `dspy.Example` demos directly via `named_predictors()`, `signature.with_instructions(...)`, and `signature.with_updated_fields(...)`.
- In default candidate assemblies (`protected_snapshot=False`), `verify_optimizer_output()` checks manifest SHA-256, payload file set/hashes/sizes/tree hash, absence of symlinks and `.pkl`/`.pickle`/`.dill` files, and byte-exact agreement between `gepa_optimizer_output/gepa_state.json` and `GEPA_OPTIMIZED_STATE` before returning state to `build_program()`.
- In protected snapshot mode (`protected_snapshot=True`), filesystem reads and tracing imports are omitted so the rendered candidate satisfies `validate_generated_program_snapshot_sources` (the Soomfon snapshot membrane in `soomfon_evaluation_runtime.py` / `soomfon_evaluation_schema.py`).
- Passes `_verify_generated_program_surfaces_safety`, fresh-process `eval_behavior.py` refresh, `program-run`, and executable `execute_run_receipt` local replay with **`DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256` completely unset**.

### Executable vs. artifact-only materialization classification (AK10297)

Nonprotected materialization (`protected_snapshot=False`) can still materialize hash-bound optimizer artifacts that lack `gepa_state.json` (for example, legacy non-pickle `compiled.bin` payloads) or whose post-rewrite behavior refresh fails, while remaining strictly fail-closed at execution time. To prevent consumers from confusing artifact-only materialization with an executable candidate, `materialize_gepa_refinement_candidate` classifies every materialized candidate via `classify_gepa_materialization_state` and records explicit readiness fields alongside the existing v1 schema keys (`status: "materialized"`, `gepa_refinement.status: "materialized_local_candidate"`, `behavior_refresh.status: "refreshed"`):

| Case | `materialization_mode` | `executable` | `state_present` | `non_executable_reason` | `behavior_refresh.execution_succeeded` |
|---|---|---|---|---|---|
| Valid `gepa_state.json` + passing `eval_behavior.py` (`behavior_results.json` present) | `"executable_state"` | `true` | `true` | `null` | `true` |
| Nonprotected missing `gepa_state.json` (e.g. `compiled.bin` only, no pickle) | `"artifact_only_missing_gepa_state"` | `false` | `false` | `"missing_pickle_free_gepa_state"` | `false` |
| Valid `gepa_state.json` whose behavior refresh failed | `"artifact_only_behavior_refresh_failed"` | `false` | `true` | `"behavior_refresh_failed"` | `false` |

- **Fail-closed execution:** For `"artifact_only_missing_gepa_state"`, `program.py` embeds `GEPA_OPTIMIZED_STATE = None` and `verify_optimizer_output()` raises `RuntimeError("GEPA optimizer output is missing validated pickle-free state (gepa_state.json); pickle loading is disabled")`. `intent_summary()["materialization_scope"]` reports `state_present: False`, `state_schema_version: None`, and `materialization_mode: "artifact_only_missing_gepa_state"`.
- **Protected snapshot preservation:** In `protected_snapshot=True` mode, missing `gepa_state.json` continues to fail closed during materialization (`ValueError`) and never emits an artifact-only candidate.
- **Backward compatibility:** Existing v1 top-level `status` strings are preserved for downstream foundry closure and contract validators; any breaking v2 status/schema change must be routed to its contract owner.

## 3. Nonclaims

This contract removes the pickle-backed persistence and loading blockers for trusted-local GEPA admission. It does **not** by itself establish:

- live-provider quality improvement or semantic equivalence;
- automatic winner selection, promotion, routing changes, or external authority export;
- unsealing or rebinding of historical DSPy 3.1.3 voice-turn candidates.
