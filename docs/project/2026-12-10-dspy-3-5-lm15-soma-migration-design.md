---
summary: "Design package for migrating DSPx to DSPy 3.5 with its native lm15 engine, removing mandatory litellm==1.82.1, and adopting Soma (http://127.0.0.1:1200/v1, baseline-text) as the standard local workbench backend."
read_when:
  - "Planning or executing the DSPy 3.5 + lm15 + Soma migration in DSPx."
  - "Auditing breaking DSPy 3.3.1 / LiteLLM surfaces, replay contracts, or AK task sequencing."
type: "design"
---

# DSPx Migration Design: DSPy 3.5 + Native `lm15` + Soma Workbench

## 1. Context, Decisions, and Boundaries

**Status:** Design package only (projection/orientation; no code, dependency, or AK runtime mutations performed).
**Commitment baseline:** `dspx` `main` at `15d1b0e8` (`dspx-core==0.3.0`, `dspx-forge==0.3.0`, `dspy==3.3.1`, `dspy-ai==3.3.1`, `litellm==1.82.1`, `gepa==0.1.4`, `exclude-newer = "2026-08-21T23:59:59Z"`).

### Operator Decisions Captured

1. **Product posture:** DSPx operates as an **offline DSPy workbench** on **DSPy 3.5 + native `lm15` + Soma** (`http://127.0.0.1:1200/v1`, `baseline-text`). It is no longer in the synchronous OpenDeck voice-turn hot path.
2. **AK8370 / AK4793 boundary:** All six historical DSPy `3.1.3` voice-turn candidates (`examples/voice_turn_brains/candidates/*/optimized/`) and the 469-entry AK4793 inventory (`examples/voice_turn_brains/README.md`, `manifest-index.json`, `ai-control-brains.json`) remain **permanently sealed and untouched**. Per `docs/project/voice-turn-pickle-free-successor-readiness.md` (`bc99caac`), AK8370 will be retired once the workstation replaces its OpenDeck hook; this migration does not unblock, execute, or mutate those sealed artifacts.
3. **Authority boundary:** Per `AGENTS.md`, this document is a repo-local design projection. Execution authority, decision gates (including amending Decision 118 for DSPy 3.5 / `dspy-ai` / optional `litellm`), and task claims live in AK (`ak`). DSPx artifacts remain empirical/local evidence and do not authorize production activation.

### Upstream DSPy 3.5 Facts Requiring Verification in Wave M0

DSPy `3.5.0` (released 2026-11-10) introduces four structural changes relative to `3.3.1`:

- **Bundled `lm15` engine replaces mandatory LiteLLM:** `litellm` and the OpenAI Python SDK move out of core `dspy` `Requires-Dist` into optional extras (`dspy[litellm]`). Native `lm15` handles OpenAI-compatible HTTP routes directly.
- **`BaseLM.forward()` / `aforward()` removed as integration hooks:** Custom integrations must implement an `lm15` **Engine** (`complete(request: dspy.lm15.Request) -> dspy.lm15.Response`, plus async `acomplete`) passed to `dspy.LM(..., engine=...)`, rather than overriding `BaseLM.forward()`.
- **Typed `dspy.lm15` request/response/error surface:** `dspy.lm15.Request` and `dspy.lm15.Response` replace legacy OpenAI-dict calls and `dspy.core.types` `LMRequest`/`LMResponse` contracts; `Adapter.format()` returns an `lm15` `Prompt`.
- **Default adapter changed to `XMLAdapter`:** DSPy 3.5 defaults to `XMLAdapter(use_native_function_calling=True)` instead of `ChatAdapter` (`[[ ## field ## ]]`). `ChatAdapter` remains available when explicitly configured.

> **Fail-closed rule:** Exact `dspy.lm15` symbol names, `BaseLM.load_state` / `copy` behavior, `dspy-ai==3.5.0` shim existence, and the exact `gepa` version pinned by `dspy==3.5.0` MUST be verified in an isolated compatibility probe (Wave M0) before any canonical source or lockfile edit.

---

## 2. Breaking-Surface Audit

Every surface below was verified against `15d1b0e8`. Notably, **zero files in `packages/dspx-core/src/` or `apps/forge/src/` import `litellm` directly**; all LiteLLM coupling is in packaging pins, external-owner (`tryinget-dspy-lm-auth`) identity tables, `LITELLM_LOCAL_MODEL_COST_MAP` env toggles, and tests.

| Severity | Surface / Files | Current 3.3.1 / LiteLLM Coupling | Required 3.5 / `lm15` Action |
|---|---|---|---|
| **P0 — Packaging & Lock** | `packages/dspx-core/pyproject.toml` (L18–23)<br>`pyproject.toml` (L7)<br>`docs/engineering.local.md` (L13) | Pins `dspy==3.3.1`, `dspy-ai==3.3.1`, `litellm==1.82.1`. Root `exclude-newer = "2026-08-21T23:59:59Z"` predates DSPy 3.5.0 (2026-11-10). | Advance `exclude-newer` to a new transaction-specific immutable cutoff; pin exact `dspy==3.5.x`; drop mandatory `litellm==1.82.1`; drop `dspy-ai` (subject to M0 check + Decision 118 amendment). |
| **P0 — Typed LM Adapter** | `packages/dspx-core/src/dspx/dspy_typed_lm.py`<br>`packages/dspx-core/src/dspx/provider_runtime.py`<br>`packages/dspx-core/src/dspx/provider_contract.py`<br>`packages/dspx-core/src/dspx/image_effects.py` | Subclasses `dspy.BaseLM` with `forward_contract = "typed_lm"` and overrides `forward(LMRequest) -> LMResponse` / `aforward(...)`; imports `LMRequest`, `LMResponse`, `LMTextPart`, `LMImagePart`, `LMUsage`, `LMTransportError`, `LMUnsupportedFeatureError` from `dspy` / `dspy.core.types`. | Replace `BaseLM.forward()` subclassing with a DSPx **`lm15` Engine** (`DSPxLM15Engine`) implementing `complete(Request) -> Response` (and sync-only `acomplete` refusal), bound via `dspy.LM(model, engine=...)` (or thin `BaseLM` wrapper if state/copy hooks require it—verified in M0). Preserve distinct DSPx `ProviderRequest`/`ProviderResult`/`EffectDisposition` domain types. |
| **P0 — Default Adapter Shift** | `packages/dspx-core/src/dspx/stub_provider.py`<br>`scripts/ci/installed-core-golden-path.sh` (L109)<br>`packages/dspx-core/src/dspx/services/program_runtime_episode.py`<br>`packages/dspx-core/src/dspx/services/reading_pilot.py` | DSPy 3.5 defaults to `XMLAdapter` instead of `ChatAdapter`. `StubProvider` + `DSPX_REPLAY_FIXTURE_JSON='{"urgency":"high"}'` and offline tests assume `ChatAdapter` formatting/parsing unless explicitly configured. | Decide and enforce one explicit adapter contract for DSPx stub/replay paths (either pin explicit `dspy.ChatAdapter()` where JSON/section fixtures expect it, or update stub fixture formatting for `XMLAdapter`) and record adapter identity in runtime receipts. |
| **P0 — Image Privacy Guard** | `packages/dspx-core/src/dspx/image_privacy.py` (L19–113, L387)<br>`packages/dspx-core/src/dspx/image_execution.py` | Hardcodes `version("dspy") == "3.3.1"` (L69); hashes 8 internal DSPy module files (`dspy.core.types`, `dspy.clients.base_lm`, `dspy.adapters.chat_adapter`, etc.); inspects 21 internal method `__code__` objects (`BaseLM._prepare_lm_call`, `ChatAdapter._call_preprocess`, etc.); subclasses `ChatAdapter` (`BoundedImageChatAdapter`) and asserts `dspy.settings.adapter is None`. | Re-baseline `runtime_identity()` and `_sdk_methods()` against DSPy 3.5's `lm15` + `ChatAdapter` internals, and verify `BoundedImageChatAdapter` against `lm15` `Prompt` formatting. |
| **P1 — Topology & GEPA** | `packages/dspx-core/src/dspx/services/program_topology.py` (L61–83)<br>`packages/dspx-core/src/dspx/services/optimize_service.py` (L268, L649–710)<br>`tests/test_optimize_gepa_*.py` | `_PROGRAM_OF_THOUGHT_INTERPRETER_KEYWORDS` allowlists only `"3.1.3"`, `"3.3.0"`, `"3.3.1"` and fails closed on `"3.5.0"`. GEPA tests assert `dspy_version == "3.3.1"` and `gepa == "0.1.4"`. | Verify `ProgramOfThought` constructor signature and `dspy.GEPA` / `ScoreWithFeedback` import paths in M0; add `"3.5.x"` to `_PROGRAM_OF_THOUGHT_INTERPRETER_KEYWORDS`; update GEPA version assertions. |
| **P1 — Packaging CI** | `scripts/ci/package-check.sh` (L79, L102–103)<br>`tests/test_verify_full_closure_pem.py` | Asserts `expected = {"dspy": "3.3.1", "dspy-ai": "3.3.1", "gepa": "0.1.4"}` and `"dspy==3.3.1"` / `"dspy-ai==3.3.1"` in wheel `Requires-Dist`. | Update expected versions to `3.5.x` + resolved `gepa`; add explicit **negative assertion** that `litellm` is NOT installed in the base `dspx-core` wheel venv. Keep `test_verify_full_closure_pem.py` rule (update docstring note). |
| **P1 — Frozen 3.3.1 External-Owner Contracts** | `soomfon_evaluation_contract.py` (L119–127, L424, L468)<br>`soomfon_evaluation_owner.py` (L76–109)<br>`soomfon_evaluation_schema.py` (L166–247)<br>`soomfon_provider_outcome_receipt_identity.py`<br>`provider_outcome_receipt_identity.py` & `*_contract.py`<br>`program_foundry_gepa_comparison_jury_owner.py` & `*_provider.py`<br>`program_oracle_semantic_gate4_contract_v11.py` | Hardcode `dspy==3.3.1`, `dspy-ai==3.3.1`, `litellm==1.82.1`, exact wheel/RECORD SHA-256 digests for `dspy`/`litellm`, and `LITELLM_LOCAL_MODEL_COST_MAP=True` for external `tryinget-dspy-lm-auth` runs. | **Disposition required (not silent deletion):** These are historical DSPy `3.3.1` / `dspy-lm-auth` contracts. Keep their schema/hash verification tests running against **mocked/injected metadata** (never asserting live installed `litellm==1.82.1` or `dspy==3.3.1` in the 3.5 venv), and mark `soomfon_evaluation_*` as frozen historical 3.3.1 contracts (retirable alongside AK8370). |
| **P2 — Receipts & Replay** | `packages/dspx-core/src/dspx/run_receipts.py` (L418–485, L707–825)<br>`packages/dspx-core/src/dspx/services/run_replay_service.py`<br>`packages/dspx-core/src/dspx/services/program_runtime_outcomes.py` | `run_replay_service.py` restricts execution replay to `provider == "stub"` and hashes `provider_details` (`effect_contract: "dspx-provider-effect-v1"`). `program_runtime_outcomes.py` inspects `("dspy", "dspy-ai")`. | Preserve `dspx-provider-effect-v1` schema for stub replay; add additive `engine_kind` / `adapter_class` fields only under a versioned receipt extension or keep `provider_details` backward-compatible for stub replay checks. |

---

## 3. Optional `dspy[litellm]` Posture

1. **Base `dspx-core` is LiteLLM-free:** Remove `"litellm==1.82.1"` from `[project].dependencies` in `packages/dspx-core/pyproject.toml`. Base `dspx-core` installs only `dspy==3.5.x` (native `lm15`), cutting transitive dependency count and cold-start import latency.
2. **Forbidden silent fallback:** DSPx must **never** instantiate `dspy.LM(..., engine="auto")`. Any built-in DSPy engine invocation must pass `engine="lm15"` explicitly (or pass DSPx's own `DSPxLM15Engine` instance), so missing native support fails closed instead of probing for LiteLLM.
3. **Optional extra posture (recommended: expose explicit opt-in extra, off by default):**
   - Add an optional extra in `packages/dspx-core/pyproject.toml`:
     ```toml
     [project.optional-dependencies]
     litellm-compat = ["dspy[litellm]==3.5.0"] # exact pin verified in M0
     ```
   - Per `docs/project/package-release.md`, optional extras are **not** installed by base `pip install dspx-core` and are **not** required by release smoke checks.
   - Do **not** restore `LITELLM_LOCAL_MODEL_COST_MAP` toggles in core provider code; keep that toggle isolated strictly inside any retained historical `tryinget-dspy-lm-auth` compatibility modules.
4. **Closure & packaging invariant:** `scripts/ci/package-check.sh` must assert `PackageNotFoundError` for both `tryinget-dspy-lm-auth` and `litellm` in the clean base `dspx-core` venv.

---

## 4. Soma `lm15` Contract (Standard Local Backend)

**Canonical workstation endpoint (from `docs/project/voice-turn-routing.md`):**
- Base URL: `http://127.0.0.1:1200/v1` (IP-literal loopback HTTP; old port `1234` is retired).
- Model alias: `baseline-text` (Soma echoes `baseline-text` in the response `model` field).
- Policy opt-in for live network dispatch: `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1` (never set during offline verification).

### Architectural Choice: Governed `DSPxLM15Engine` vs. Direct Built-In `lm15`

| Property | Option 1 (Recommended Default): `DSPxLM15Engine` wrapping `OpenAICompatibleProvider` | Option 2 (Opt-In Workbench Escape Hatch): Direct `dspy.LM("openai/baseline-text", api_base=..., engine="lm15")` |
|---|---|---|
| Loopback-only IP-literal enforcement | Enforced (`_validated_endpoint` rejects non-loopback, DNS, credentials, redirects) | Not enforced by upstream `lm15` |
| `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1` gate | Enforced pre-dispatch (`PREFLIGHT_REJECTED` if unset) | Bypassed unless wrapped |
| Exact `baseline-text` model-echo check | Enforced (`payload["model"] == self.model`) | Not enforced by upstream `lm15` |
| Zero retries & `EffectDisposition` latching | Enforced (`retries=0`, terminal `EFFECT_INDETERMINATE` latch, `ProviderAttemptEvent` ring buffer) | Upstream `lm15` retry/error semantics |
| DSPy 3.5 `lm15` Request/Response compliance | Native `complete(dspy.lm15.Request) -> dspy.lm15.Response` | Native built-in `lm15` OpenAI-compatible engine |
| Receipt & replay integration | Emits `dspx-provider-effect-evidence-v1` + `provider_details` | Advisory workbench runs only; no DSPx effect envelope |

**Recommendation:** Adopt **Option 1 (`DSPxLM15Engine` over `OpenAICompatibleProvider`)** as the canonical `DSPX_PROVIDER=openai-compatible` (and convenience preset `soma` alias if desired, resolving to `http://127.0.0.1:1200/v1` + `baseline-text`) path in `provider_registry.py`.
- `DSPxLM15Engine` translates `dspy.lm15.Request` -> DSPx `ProviderRequest` -> `OpenAICompatibleProvider.invoke(...)` -> `ProviderResult` -> `dspy.lm15.Response`.
- Unsupported `lm15` request features (tools, streaming, non-text parts outside admitted image sessions, async `acomplete`, non-allowlisted generation controls) fail closed **before dispatch** with typed `dspy.lm15` errors and `EffectDisposition.PREFLIGHT_REJECTED`.
- `DSPX_PROVIDER` still defaults to explicit selection (or `stub` where `allow_stub_default=True`); Soma is never implicitly dialed during offline tests or CI.
- Document Option 2 (`dspy.LM("openai/baseline-text", api_base="http://127.0.0.1:1200/v1", api_key="soma-local", engine="lm15")`) solely for standalone pure-DSPy notebook/workbench prototyping outside DSPx receipted runs.

---

## 5. Phased Migration Plan

### Wave M0 — Isolated Compatibility Probe & Pin Verification (No Canonical Edits)
- Create a throwaway scratch venv under `$TMPDIR` (never touching host `.venv` or `uv.lock`) to inspect `dspy==3.5.x` from PyPI.
- Record a probe report (`docs/project/2026-12-XX-dspy-3-5-compatibility-probe.md`) verifying:
  1. Exact `dspy` 3.5 patch version, `Requires-Dist` (confirming `litellm` absent), `dspy-ai` shim status, and resolved `gepa` version.
  2. Exact `dspy.lm15` public API (`Request`, `Response`, `Message`, content parts, `Usage`, error hierarchy, custom `engine` protocol, `BaseLM.load_state` / `copy`).
  3. `XMLAdapter` vs `ChatAdapter` formatting/parsing behavior with `StubProvider` and `BoundedImageChatAdapter`.
  4. `dspy.ProgramOfThought` interpreter keyword (`interpreter_factory` vs changed) and `dspy.GEPA` / `ScoreWithFeedback` imports.
- **Decision gate G0:** Record AK decision amending Decision 118 (exact `dspy==3.5.x` pin, dropping `dspy-ai` if redundant, dropping mandatory `litellm==1.82.1`, approving `exclude-newer` bump, and approving frozen 3.3.1 historical contract disposition).

### Wave M1 — `lm15` Engine Kernel & Adapter Contract
- Implement `DSPxLM15Engine` (replacing `BaseLM.forward()` / `aforward()` in `dspy_typed_lm.py`) for both `StubProvider` and `OpenAICompatibleProvider`.
- Preserve distinct DSPx domain types (`ProviderRequest`, `ProviderResult`, `EffectDisposition`, `ProviderAttemptEvent`) and `provider_runtime.py` evidence envelopes (`dspx-provider-effect-evidence-v1`).
- Implement explicit adapter posture for stub/replay paths (ensuring `DSPX_REPLAY_FIXTURE_JSON` deterministic parsing under DSPy 3.5).
- Update `image_privacy.py`, `image_effects.py`, and `image_execution.py` to DSPy 3.5 `lm15` types and re-baselined `runtime_identity()`.

### Wave M2 — Canonical Exact-3.5 Dependency Transaction & LiteLLM Removal
- Atomically update:
  - `pyproject.toml` (`exclude-newer` immutable transaction cutoff),
  - `packages/dspx-core/pyproject.toml` (`dspy==3.5.x`, drop `litellm==1.82.1`, optional `litellm-compat` extra),
  - `uv.lock`,
  - `docs/engineering.local.md` (updated `exclude-newer` note),
  - `program_topology.py` (`3.5.x` interpreter keyword) and `optimize_service.py` (if GEPA imports changed).
- Update `soomfon_evaluation_*`, `provider_outcome_receipt_*`, and `program_foundry_gepa_comparison_jury_*` tests so historical 3.3.1 contracts remain verifiable via mocked metadata without requiring `litellm` or `dspy==3.3.1` in the live venv.

### Wave M3 — Soma Standard Local Backend & Workbench Ergonomics
- Standardize Soma loopback configuration (`http://127.0.0.1:1200/v1`, `baseline-text`) in `provider_registry.py` (preserving explicit override env vars `DSPX_OPENAI_COMPAT_API_BASE` / `DSPX_OPENAI_COMPAT_MODEL` and `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1` opt-in).
- Add offline `httpx.MockTransport` tests proving full `dspy.Predict` / `dspy.ChainOfThought` / `dspy.GEPA` execution through `DSPxLM15Engine` -> `OpenAICompatibleProvider` with Soma-shaped payloads (including `baseline-text` echo, mismatch rejection, and zero-retry `EFFECT_INDETERMINATE` latching).
- Update `docs/project/voice-turn-routing.md` and `docs/ARCHITECTURE.md` to reflect the offline DSPy 3.5 + `lm15` + Soma workbench posture (leaving AK4793 files untouched).

### Wave M4 — Packaging, Replay, and Full Verification Checks
- Update `scripts/ci/package-check.sh` and `scripts/ci/installed-core-golden-path.sh` to verify `dspy==3.5.x`, resolved `gepa`, and **absence of `litellm`** in the clean base `dspx-core` wheel venv.
- Run all repo-declared verification tiers (Section 6).

---

## 6. Verification Checks (Test, Replay, and Packaging)

All verification below is **offline and credential-free** (no live Soma calls in CI/gates; live Soma smoke is a separate operator-authorized step with `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1`).

1. **Static & Type Checks:**
   - `just fmt` / `just lint` (`ruff`)
   - `just typecheck` (`uv run --no-sync ty check packages/dspx-core/src apps/forge/src`)
   - `just task-scope-check task_id=<AK-ID> mode=working-tree`
2. **Unit & Contract Test Tiers:**
   - `DSPxLM15Engine` + `StubProvider` + `OpenAICompatibleProvider` (`httpx.MockTransport`) tests: typed `lm15` request/response, pre-effect rejection of tools/async/streaming/non-loopback/model-mismatch, `EffectDisposition` latching, zero retries, secret-free `dump_state`/`load_state`/`copy`.
   - `image_privacy` + `image_effects` + `image_execution` offline suite with DSPy 3.5 `runtime_identity()`.
   - `program_topology` (`ProgramOfThought` on 3.5.x) and `optimize_service` (GEPA stub + progress ownership) suites.
   - Historical 3.3.1 contract tests (`soomfon_evaluation_*`, `provider_outcome_receipt_*`) passing with mocked distribution metadata and zero dependency on installed `litellm`.
3. **Replay Check:**
   - `just replay-provenance-check` and `run_replay_service.py` execution replay suite pass on stub receipts with deterministic `provider_identity` hash match and explicit adapter consistency.
4. **Packaging & Clean-Wheel Check:**
   - `scripts/ci/package-check.sh` (from physical scratch path per `d69a5903`): builds `dspx_core` and `dspx_forge` wheels/sdists, installs into clean venvs with `PYTHONPATH` unset, executes `installed-core-golden-path.sh`, generates/validates CycloneDX wheel + environment SBOMs, and proves:
     - `dspy==3.5.x` matches `uv.lock` and wheel metadata,
     - `litellm` and `tryinget-dspy-lm-auth` raise `PackageNotFoundError` in base `dspx-core` venv.
5. **Sealed Inventory Immutability Check:**
   - `git diff -- examples/voice_turn_brains/` is empty; AK4793 inventory hash tests remain green.
6. **Batch Readiness Gate:**
   - `just check` and `just verify-full --plan` (plus owner-admitted `just verify-full` before any release).

---

## 7. Rollback Plan

Because source code (`BaseLM.forward()` vs `lm15` Engine) and lockfile (`dspy==3.3.1` + `litellm==1.82.1` vs `dspy==3.5.x`) are coupled across generations, **never mix 3.3.1 and 3.5 source/lock generations**.

1. **Pre-cutover safety:** Wave M0 runs strictly in scratch outside the repo; `main` stays on `15d1b0e8` until G0 passes.
2. **Atomic revert procedure:** If Wave M1–M4 uncovers an unresolvable upstream DSPy 3.5 / `lm15` / GEPA regression:
   - Revert the migration commit(s) cleanly back to the `15d1b0e8` commitment baseline (restoring `pyproject.toml` `exclude-newer = "2026-08-21T23:59:59Z"`, `packages/dspx-core/pyproject.toml` exact `dspy==3.3.1` / `dspy-ai==3.3.1` / `litellm==1.82.1`, `uv.lock`, `dspy_typed_lm.py`, `image_privacy.py`, and `scripts/ci/package-check.sh`).
   - Re-sync host `.venv` via `uv sync --frozen` and verify `just check` + `scripts/ci/package-check.sh`.
3. **Data & receipt preservation:** Never delete or rewrite receipts produced under 3.3.1 or 3.5; receipts carry `dspy_version` and `provider_identity` hashes so historical artifacts remain auditable across rollbacks. Sealed AK4793 files are untouched in both forward and rollback paths.
4. **Published package rollback:** Per `docs/project/package-release.md`, do not publish `dspx-core` / `dspx-forge` on DSPy 3.5 until M4 is green; if a bad version were ever published, stop dispatches and yank/patch forward rather than overwriting bytes.

---

## 8. Proposed AK Task Breakdown

*(Projection only — author and claim these in AK runtime when ready to execute. Each task is scoped to one bounded wave.)*

| Seq | Proposed AK Task | Depends On | Bounded Scope | Acceptance Criteria |
|---|---|---|---|---|
| **T1** | **M0: DSPy 3.5 + `lm15` compatibility probe** | None | Scratch venv probe + `docs/project/2026-12-XX-dspy-3-5-compatibility-probe.md` | Verifies exact `dspy==3.5.x`, `gepa`, `dspy-ai` status, `dspy.lm15` engine/types/errors, `XMLAdapter` vs `ChatAdapter`, and `ProgramOfThought`/`GEPA` APIs; zero repo code/lock edits. |
| **T2** | **G0: Record AK decision amending Decision 118 for DSPy 3.5** | T1 | AK decision record + ADR projection under `docs/adr/` | Owner records exact `dspy==3.5.x` pin, `exclude-newer` cutoff, removal of mandatory `litellm==1.82.1` (+ optional `litellm-compat` extra posture), `dspy-ai` disposition, and frozen 3.3.1 Soomfon/Foundry contract disposition. |
| **T3** | **M1: Migrate typed LM kernel to `DSPxLM15Engine` + adapter contract** | T2 | `dspy_typed_lm.py`, `provider_runtime.py`, `provider_contract.py`, `stub_provider.py`, `image_effects.py`, `image_privacy.py`, `image_execution.py`, corresponding unit tests | `DSPxLM15Engine` passes all typed-LM, stub, mock-HTTP, and image-privacy offline tests under DSPy 3.5; zero `BaseLM.forward()` hooks remain. |
| **T4** | **M2: Canonical DSPy 3.5 dependency transaction & historical 3.3.1 contract decoupling** | T3 | `pyproject.toml`, `packages/dspx-core/pyproject.toml`, `uv.lock`, `docs/engineering.local.md`, `program_topology.py`, `optimize_service.py`, `soomfon_evaluation_*` / `provider_outcome_receipt_*` / `program_foundry_*` tests | Exact `dspy==3.5.x` locked, `litellm` removed from base deps, `just fmt lint typecheck` + offline `pytest` green, historical 3.3.1 contract tests pass via mocked metadata, AK4793 files untouched. |
| **T5** | **M3: Soma `lm15` standard local backend & workbench docs** | T4 | `provider_registry.py`, `openai_compatible_provider.py` (if preset helpers added), mock Soma tests, `docs/project/voice-turn-routing.md`, `docs/ARCHITECTURE.md` | Soma (`http://127.0.0.1:1200/v1`, `baseline-text`) verified via `httpx.MockTransport` through `DSPxLM15Engine` with loopback/policy/echo/latch guarantees; optional operator-authorized live Soma smoke documented separately. |
| **T6** | **M4: Packaging, replay, and SBOM verification alignment** | T5 | `scripts/ci/package-check.sh`, `scripts/ci/installed-core-golden-path.sh`, `tests/test_verify_full_closure_pem.py`, `run_replay_service.py` checks | `package-check.sh` proves `dspy==3.5.x` installed and `litellm` absent in clean `dspx-core` wheel venv; `just replay-provenance-check` and `just check` green. |
| **T7** | **AK8370 retirement (external dependency)** | Workstation OpenDeck hook replacement | AK task 8370 disposition + `docs/project/voice-turn-pickle-free-successor-readiness.md` status note | Once workstation removes DSPx from the synchronous OpenDeck hot path, close/retire AK8370 in AK while keeping AK4793 files permanently sealed. |
