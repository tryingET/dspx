---
summary: "Operating contract for graduated DSPy 3.5 dspy.RLM and explicit opt-in sandboxed dspy.Flex in DSPx."
read_when:
  - "Using or modifying DSPy 3.5 RLM, JSON History persistence, RLM image cropping, or opt-in dspy.Flex."
type: "reference"
---

# DSPy 3.5 `dspy.RLM` and Opt-In Sandboxed `dspy.Flex`

## 1. Graduated `dspy.RLM` (`dspx.services.program_rlm`)

- **Zero-ambient-effect sandbox defaults:** `build_zero_ambient_python_interpreter_factory` constructs DSPy's Deno/Pyodide `PythonInterpreter` with `enable_read_paths=[]`, `enable_write_paths=[]`, `enable_env_vars=[]`, `enable_network_access=[]`, and `sync_files=False`.
- **No silent `LocalInterpreter` fallback:** DSPy's `LocalInterpreter` is explicitly refused unless `allow_unsandboxed_local_interpreter=True` is passed, which stamps `sandbox_posture="unsandboxed_local_subprocess_opt_in"` and `zero_ambient_effects=False` into the run receipt.
- **Pickle-free JSON `dspy.History` (`dspx-rlm-history-v1`):** `save_rlm_history` / `load_rlm_history` persist and verify `dspy.History` (including `REPLEntry` events via `restore_repl_events`) with `0o600` private permissions, SHA-256 verification, and explicit `restores_interpreter_variables: false` metadata.
- **Image admission and cropping:** All image inputs pass through `admit_rlm_image` (enforcing `dspx.image_admission.CEILINGS`, stripping EXIF metadata, and forbidding host file paths / remote URLs). With `allow_image_cropping=True`, RLM receives `sandbox_packages=("pillow",)` and a bounded pure `crop_image` tool recording every crop commitment in `dspx-rlm-run-receipt-v1` without raw pixel bytes.

## 2. Explicit Opt-In Sandboxed `dspy.Flex` (`dspx.services.program_flex`)

- **Fail-closed default:** `FlexConfig.allow_flex` defaults to `False`. Construction, source binding, execution, extraction, persistence, and loading all raise `FlexOptInRequiredError` unless `allow_flex=True` is passed explicitly.
- **Static AST verification (`verify_flex_module_source`):** Every candidate `module_src` is statically verified before binding, saving, loading, or executing (allowlisted pure imports and safe `dspy.*` primitives only; blocks ambient imports, `eval`/`exec`/`open`, dunder escapes, `dspy.LM`, `dspy.configure`, `dspy.settings`, and nested `dspy.Flex`).
- **Separate persistence schema (`dspx-gepa-flex-state-v1`):** Pure-data `dspx-gepa-state-v1` continues rejecting `dspy.Flex`. Opt-in Flex artifacts persist to `gepa_flex_state.json` explicitly tagged `contains_sandboxed_module_src: true`, `allow_flex_opt_in_required: true`, `authority_status: "advisory_local_evidence_only"`, and zero pickle files.
