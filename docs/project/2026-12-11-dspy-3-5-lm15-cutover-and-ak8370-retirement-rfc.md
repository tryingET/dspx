---
summary: "Accepted Decision 204 RFC (superseding Decision 118) documenting DSPy 3.5.0 + native lm15 cutover (litellm/dspy-ai removed), Soma local workbench posture, and formal AK8370 retirement."
read_when:
  - "Reviewing or authorizing the amendment/supersession of AK Decision 118 for DSPy 3.5.0 and native lm15."
  - "Verifying the formal retirement record for AK8370 and the permanent seal on historical AK4793 voice-turn artifacts."
  - "Executing the AK decision gate and supersession commands for AK10177."
type: "rfc"
---

# RFC: Amend Decision 118 for DSPy 3.5.0 + native `lm15` cutover and formal AK8370 retirement

## Status

**Accepted by AK Decision 204 (supersedes Decision 118; executed under AK10177 on 2026-12-11).**

- **Runtime authority:** AK Decision `204` (`architecture`, `unblocked`, `accepted`, receipts `28378`–`28383`) supersedes Decision `118` (`superseded`, `superseded_by: 204`, `needs_disposition: []`, receipt `28392`).
- **Controlling review memo:** [`2026-12-11-review-dspy-3-5-lm15-cutover-memo.md`](2026-12-11-review-dspy-3-5-lm15-cutover-memo.md) (`review_outcome: ready_for_adr`).
- **Accepted ADR:** [`../adr/20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md`](../adr/20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md) (`Status: Accepted`).
- **Superseded decision records:** Decision 118 ([`../adr/20260809-dspy-3-3-typed-lm-hard-cutover.md`](../adr/20260809-dspy-3-3-typed-lm-hard-cutover.md), [`2026-08-09-dspy-3-3-typed-lm-hard-cutover-rfc.md`](2026-08-09-dspy-3-3-typed-lm-hard-cutover-rfc.md), [`2026-08-09-dspy-3-3-typed-lm-hard-cutover-implementation-plan.md`](2026-08-09-dspy-3-3-typed-lm-hard-cutover-implementation-plan.md)).
- **Migration design reference:** [`2026-12-10-dspy-3-5-lm15-soma-migration-design.md`](2026-12-10-dspy-3-5-lm15-soma-migration-design.md) (`deeea972`).

## 1. Trigger and empirical evidence

Decision 118 established the typed hard cutover on DSPy `3.3.0` (`dspy==3.3.0` and `dspy-ai==3.3.0`, later bumped to `3.3.1` with `litellm==1.82.1` and `gepa==0.1.4`) using `DSPyTypedLMAdapter(dspy.BaseLM)` with `forward_contract = "typed_lm"` over `dspy.core.types` and required a Decision 118 amendment before dropping `dspy-ai` or changing the exact pinned dependency contract.

Two landed architectural shifts now supersede the 3.3-era clauses of Decision 118 while preserving its core provider-port and effect-authority invariants:

1. **DSPy 3.5.0 + native `lm15` + Soma workbench cutover landed on `main`:**
   - **AK10170** (`1e3bacb0`, AK evidence `25372`, completed 2026-12-10): upgraded `dspx-core` to `dspy==3.5.0` (with upstream-resolved `gepa==0.1.4`), advanced `pyproject.toml` `exclude-newer` to `"2026-12-10T23:59:59Z"`, removed mandatory `litellm==1.82.1` and `dspy-ai==3.3.1` (dropping 25 transitive packages), migrated `DSPyTypedLMAdapter` to DSPy 3.5's native `lm15` Engine contract (`DSPxLM15Engine` + `_RefusingAsyncLM15Engine` over `dspy.lm15` types), added `create_soma()` targeting `http://127.0.0.1:1200/v1` (`baseline-text`), re-baselined `image_privacy.py` to `dspy==3.5.0`, and enforced `PackageNotFoundError` for `litellm`, `dspy-ai`, and `tryinget-dspy-lm-auth` in `scripts/ci/package-check.sh`.
   - **AK10173** (`7b582a33`, AK evidence `25375`, completed 2026-12-10): migrated all remaining legacy `dspy.core.types` tests to `dspy.lm15` (zero `dspy.core.types` references remaining repo-wide) and fixed three DSPy 3.5 boundary issues (`DSPyTypedLMAdapter.acall` explicit refusal, pre-snapshot `image_request_from_lm` check in `image_effects.py`, and `dspy.Reasoning` field allowance in `image_source_profile.py`).
   - **AK10175** (`d6db5ef2`, AK evidence `25377`, completed 2026-12-10): disabled DSPy 3.5 disk cache (`cache=False`) in `provider_registry.create` and `provider_registry.create_from_env`, unwrapped `lm15` error codes across `__cause__`/`__context__` chains in `program_surfaces.py` and `program_runtime_episode.py`, and updated GEPA 0.1.4 transition/materialization test assertions to `3.5.0`.
   - **AK10176** (`a95ec8e6`, AK evidence `25460`, `25461`, `25462`, completed 2026-12-11): formally retired `ProgramOfThought` topology materialization on DSPy 3.5 after upstream removed `ProgramOfThought` (declarations remain inspectable; draft verification and generation reject them fail-closed).
   - **Current locked dependency commitment baseline:** `uv.lock` SHA-256 `ac959fc772284950b7807a40f25e33135ecfcefe4a7f57da35ed0e6d06a25ca7` (`dspy==3.5.0`, `gepa==0.1.4`, `exclude-newer = "2026-12-10T23:59:59Z"`, zero `litellm`, zero `dspy-ai`).
2. **AK8370 voice-turn hot-path cutover and retirement completed:**
   - **AK8370** (AK evidence `25329`, `25373`; completed 2026-12-10 with disposition `materializer_fixed_and_caller_cutover_complete`; documented in `bc99caac` and `54df4e00`):
     - `softwareco/infra/workstation` (`269901b5d`) replaced the 4-layer `LACP -> DSPx -> Soma` hardware voice-turn path with direct OpenDeck->Soma calls (zero remaining references to `ai-control-brains.json`).
     - OpenDeck was quiesced and replaced by `softwareco/owned/soomfon-control` (sole HID owner of `n3-8730DB780521`).
     - `local-ai-control-plane` (`LACP`) was archived read-only (`55b6d2b`, tag `archive/2026-12-lacp-final`, Phase 3 zero-caller check passed).
     - DSPx commit `3b208c64` fixed the GEPA candidate materializer (`path.read_bytes()` instead of denied `path.open()`), while all six historical DSPy 3.1.3 optimized candidates and the 469-entry AK4793 inventory (`examples/voice_turn_brains/`) remain permanently sealed and untouched.
     - Future non-pickle GEPA state persistence and pure-Python candidate materializer work is tracked independently under **AK10193** rather than blocking AK8370 or Decision 118.

## 2. Problem and governance gap

1. **AK Decision 118 is out of sync with landed DSPy 3.5.0 architecture:** Decision 118 still specifies DSPy `3.3.0`, `dspy-ai==3.3.0`, `forward_contract = "typed_lm"`, and `dspy.core.types` (`LMRequest`/`LMResponse`), and explicitly states that dropping `dspy-ai` requires amending the decision.
2. **AK decision state machine requires a superseding decision:** In AK's decision state machine v2 (`ak decision transitions`), an already `accepted` / `unblocked` decision cannot be edited in place with `revise-rfc`; its only legal forward edge is `unblocked -> superseded` via `ak decision advance 118 --state superseded --authority <authority> --superseded-by <NEW_DECISION_ID>`.
3. **Formal retirement linkage for AK8370 and frozen 3.3.1 contracts:** Although AK8370 is already marked `done` in AK (`25329`, `25373`), the architecture decision record must explicitly codify (a) DSPx's offline DSPy 3.5 + `lm15` + Soma workbench posture, (b) the permanent seal on the six historical 3.1.3 candidates and AK4793 inventory, (c) the frozen historical disposition of 3.3.1 external-owner contracts (`soomfon_evaluation_*`, `provider_outcome_receipt_*`, `program_foundry_gepa_comparison_jury_*`, `program_oracle_semantic_gate4_contract_v11.py`), and (d) the separation of future pickle-free GEPA materializer work (AK10193).

## 3. Clause-by-clause amendment against Decision 118

### 3.1 Invariants retained unchanged from Decision 118

The following rules from Decision 118 remain binding without weakening:

1. **DSPx-owned provider ports:** Transport providers (`StubProvider`, `OpenAICompatibleProvider`) implement DSPx-owned ports and never inherit from DSPy classes.
2. **Single anti-corruption adapter:** `DSPyTypedLMAdapter` (`packages/dspx-core/src/dspx/dspy_typed_lm.py`) remains the sole `dspy.BaseLM` subclass in DSPx.
3. **Nominal domain ownership:** DSPx `ProviderRequest`, `ProviderResult`, `EffectDisposition`, and `ProviderAttemptEvent` stay nominally distinct from upstream DSPy types and remain authoritative for invocation and receipts.
4. **Pre-effect fail-closed rejection:** Unsupported tools, non-text parts (outside admitted image-custody sessions), non-default generation controls, async calls, cancellation, and streaming fail explicitly before transport effects.
5. **Terminal indeterminate-effect latching:** `EffectDisposition.EFFECT_INDETERMINATE` is terminal (`_indeterminate_latched`), prohibits retries (`num_retries=0`), cannot be hidden as completion text, and forbids aggregate fallback or lifecycle cloning (`dump_state`/`copy`).
6. **Explicit provider allowlist & secret-free state:** No best-effort provider registration, no `MultiProviderLM`, no raw credentials or provider internals serialized into DSPy state or history.
7. **Historical evidence immutability:** AK-4722 (`unsupported_legacy_bridge`) and AK-4725 (`unsupported_real_materialization`) remain immutable historical evidence; pickle-backed GEPA whole-program payloads remain excluded from the trusted-local production matrix.

### 3.2 Clauses amended by DSPy 3.5.0 + native `lm15` + AK8370 retirement

| Area | Decision 118 (DSPy 3.3) | Proposed Amendment (DSPy 3.5.0 + `lm15`) |
|---|---|---|
| **Core DSPy & dependency pins** | `dspy==3.3.0`, `dspy-ai==3.3.0`, `gepa==0.1.1` (later `3.3.1` + `litellm==1.82.1` + `gepa==0.1.4`), `exclude-newer = "2026-08-21T23:59:59Z"`. | Pin exact `dspy==3.5.0` (upstream-resolved `gepa==0.1.4`) and `exclude-newer = "2026-12-10T23:59:59Z"` (`uv.lock` SHA-256 `ac959fc772284950b7807a40f25e33135ecfcefe4a7f57da35ed0e6d06a25ca7`). **Drop `dspy-ai` and `litellm`** from `dspx-core` dependencies and assert `PackageNotFoundError` for `litellm`, `dspy-ai`, and `tryinget-dspy-lm-auth` in `scripts/ci/package-check.sh`. |
| **Optional `litellm-compat` extra** | Not applicable (`litellm` was transitive/pinned). | **Omitted (operator-confirmed O2, landed in `1e3bacb0`):** keep `litellm-compat` omitted from the [dspx-core package manifest](../../packages/dspx-core/pyproject.toml) so base and all shipped extras stay 100% LiteLLM-free, and forbid `engine="auto"`. |
| **Upstream LM engine seam** | `DSPyTypedLMAdapter(BaseLM)` declared `forward_contract = "typed_lm"` and translated `dspy.core.types` (`LMRequest`/`LMResponse`). | `DSPyTypedLMAdapter(BaseLM)` wires `engine=DSPxLM15Engine(self)` and `async_engine=_RefusingAsyncLM15Engine(self)` with `num_retries=0`, translating `dspy.lm15` (`Request`, `Response`, `Message`, `TextPart`, `ImagePart`, `TransportError`, `UnsupportedFeatureError`). Both `acall` and `aforward` refuse async execution before dispatch. |
| **Disk cache & error unwrapping** | Default `BaseLM` cache flag; direct `exc.code` lookup. | `provider_registry.create` and `create_from_env` explicitly pass `cache=False` to disable DSPy 3.5 disk caching (AK10175 `d6db5ef2`); runtime/replay surfaces unwrap `EffectDisposition` codes across `__cause__`/`__context__` chains (up to depth 4). |
| **Provider support matrix & Soma** | Stub-first canary (`stub`), later additive `openai-compatible`. | Explicit allowlist `("stub", "openai-compatible")` with standard workstation helper `provider_registry.create_soma()` defaulting to loopback `http://127.0.0.1:1200/v1` and LLM alias `baseline-text`, still gated by IP-literal loopback validation, `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1`, exact model-echo check, zero retries, and terminal `EFFECT_INDETERMINATE` latching. |
| **Image privacy & `ProgramOfThought`** | `image_privacy.py` pinned to `3.3.1` internals; `ProgramOfThought` allowlisted `3.1.3`/`3.3.0`/`3.3.1`. | `image_privacy.py` re-baselined to `dspy==3.5.0` and `dspy.lm15` / `dspy.clients.engines.base` internals with pre-snapshot `image_request_from_lm` check; `ProgramOfThought` topology materialization formally retired fail-closed on DSPy 3.5 (AK10176 `a95ec8e6`). |
| **Frozen 3.3.1 external-owner contracts** | Active against `3.3.1` + `litellm==1.82.1`. | **No backwards compatibility needed (operator-confirmed O3):** `soomfon_evaluation_*`, `provider_outcome_receipt_*`, `program_foundry_gepa_comparison_jury_*`, and `program_oracle_semantic_gate4_contract_v11.py` carry no backwards-compatibility obligation on DSPy 3.5.0 and are approved for removal/retirement in a separate scoped code-cleanup follow-up task (until removed, existing mocked-metadata tests require zero live `dspy==3.3.1`, `dspy-ai`, or `litellm`). |
| **Voice-turn hot path & AK8370** | Open voice-turn successor question (later tracked in AK8370). | **AK8370 formally retired** (completed 2026-12-10, AK evidence `25329`, `25373`): workstation `269901b5d` cut over hardware voice-turn directly to Soma under `soomfon-control`, LACP archived read-only (`55b6d2b`, `archive/2026-12-lacp-final`), zero live callers of `ai-control-brains.json`. Six historical 3.1.3 candidates and 469-entry AK4793 inventory stay permanently sealed. Future pickle-free GEPA persistence/materialization moves to **AK10193**. |

## 4. Verification state and carried obligations

Per `AGENTS.md` (Evidence axiom), this RFC reports exact recorded verification results and open obligations without claiming a full-gate pass before completion:

### 4.1 Recorded evidence already landed

- **AK10170 / Evidence `25372` (`1e3bacb0`):** `ty check` (0 diagnostics on `src`), `ruff check`, focused `pytest` (60 passed), and `scripts/ci/package-check.sh` exit 0 (built `dspx-core` + `dspx-forge` wheels/sdists, verified `dspy==3.5.0` and `gepa==0.1.4`, proved `PackageNotFoundError` for `litellm`, `dspy-ai`, and `tryinget-dspy-lm-auth`, passed installed-core golden path, CycloneDX wheel/environment SBOMs, and Forge CLI smoke).
- **AK10173 / Evidence `25375` (`7b582a33`):** 127 fast migrated tests + all 5 image privacy/custody/effects/source-profile suites green; zero `dspy.core.types` references remaining; `ruff` and `ty` 0 diagnostics.
- **AK10175 / Evidence `25377` (`d6db5ef2`):** `just replay-provenance-check` ok, `just monorepo-check` ok, `just module-synthesis-quality-check` `gates=PASS`, 150 frozen 3.3.1 Soomfon/voice-turn tests passed, 25 OpenAI-compatible runtime + GEPA 0.1.4 tests passed.
- **AK10176 / Evidence `25460`, `25461`, `25462` (`a95ec8e6`):** 170 focused topology/architecture/capability tests passed, `ruff`/`ty` clean, `ProgramOfThought` materialization retired fail-closed on DSPy 3.5.
- **AK10179 / Evidence `25464`, `25465`, `25470` (`fee7baca`):** `optimize_service.py` refactored from 798 to 490 LOC and obsolete ratchet exemption removed; 37 + 149 focused GEPA/isolation tests passed, `ruff`/`ty` clean.
- **AK10226 / Evidence `25475`, `25477`, `25478` (`7c376a13`):** resolved post-DSPy-3.5 `ci-quality` format/`ty` regressions, `LMTransportError` unwrapping, auth-lm/soomfon/Oracle backend failures (136 passed, `ruff`/`ty` clean), and trimmed `program_oracle_semantic_backend.py` to 814 LOC.
- **AK10227 / Evidence `25484`, `25489`, `25490` (`8002416f`):** resolved all 23 post-DSPy-3.5 image custody/privacy/live-route/S15/S51 shard failures (719 + 88 tests passed, 0 failed, `ruff`/`ty` clean) and trimmed `image_effects.py` (487), `image_execution.py` (499), and `image_privacy.py` (493) under the 500-LOC ratchet.
- **AK10228 / Evidence `25491`, `25492`, `25493` (`846b2982`):** resolved all 9 post-DSPy-3.5 program runtime/replay/semantic-benchmark/direct-run shard failures (181 + 68 tests passed, `ruff`/`ty` clean) and trimmed `program_runtime_episode.py` (2732) and `program_surfaces.py` (1745) under ratchet.
- **AK8370 / Evidence `25329`, `25373` (`3b208c64`, `bc99caac`, `54df4e00`, workstation `269901b5d`, LACP `55b6d2b`):** materializer `path.read_bytes()` regression guard green, historical 3.1.3 artifacts sealed, AK4793 inventory unchanged, zero live callers remaining.

### 4.2 Remaining separate scopes (not blockers for Decision 118 supersession)

All four post-cutover stabilization tasks (`AK10179`, `AK10226`, `AK10227`, `AK10228`) are now **completed (`done`) on `main`**. The following items remain tracked separately:

- **Full offline CI shard batch & `just verify-full`:** separate batch readiness gate before any package release or publication (not yet run as a single combined batch on `HEAD`).
- **Retired 3.3.1 external-owner contract cleanup:** per operator ruling O3 (`"no backwards compatibility needed."`), `soomfon_evaluation_*`, `provider_outcome_receipt_*`, `program_foundry_gepa_comparison_jury_*`, and `program_oracle_semantic_gate4_contract_v11.py` are eligible for removal in a separate scoped code-cleanup task (outside AK10177's docs-only scope).
- **AK10193 (separate future scope):** standalone non-pickle GEPA state persistence and pure-Python candidate materializer for future trusted-local admission (not a prerequisite for Decision 118 supersession or AK8370 retirement).

No package publication or production activation is authorized by this RFC or by any DSPy 3.5.0 cutover commit until the separate release/activation decision gates pass.

## 5. Falsifiers

Reject, hold, or roll back this amendment if any of the following occur:

1. Any transport provider subclasses `dspy.BaseLM` or bypasses `DSPyTypedLMAdapter` / `DSPxLM15Engine`.
2. Any DSPx runtime path instantiates `dspy.LM(..., engine="auto")` or silently falls back to `litellm`.
3. Base `dspx-core` wheel resolution installs `litellm`, `dspy-ai`, or `tryinget-dspy-lm-auth`, or diverges from `uv.lock`.
4. `DSPyTypedLMAdapter` fails to reject unsupported `lm15` fields/tools/async/streaming pre-effect, or retries/masks `EFFECT_INDETERMINATE`.
5. `image_privacy.py` fails to verify `dspy==3.5.0` internals or allows pre-validation snapshot leakage of `ImagePart.path`.
6. Any historical AK4793 voice-turn artifact (`examples/voice_turn_brains/`) is edited, unsealed, or executed under weakened surface-safety policy.
7. Combined offline CI shards or owner-admitted `just verify-full` reveal an unresolvable DSPy 3.5.0 / `lm15` safety or replay invariant regression.

## 6. Rollback

Never mix DSPy `3.3.1` and `3.5.0` source or lock generations.

- **Bounded rollback to the 3.3.1 commitment baseline (`15d1b0e8`):** Revert the DSPy 3.5.0 cutover commits (`1e3bacb0`, `7b582a33`, `d6db5ef2`, `a95ec8e6`, and subsequent 3.5-only stabilization commits) as a unit back to `15d1b0e8` (restoring `exclude-newer = "2026-08-21T23:59:59Z"`, `dspy==3.3.1`, `dspy-ai==3.3.1`, `litellm==1.82.1`, `uv.lock`, `dspy.core.types` adapter/image-privacy code, and `scripts/ci/package-check.sh`), re-sync with `uv sync --frozen`, and quarantine 3.5-created caches/artifacts while preserving all receipts (which carry `dspy_version` and `provider_identity` hashes).
- **Historical 3.1.3 reference:** Decision 118's pre-3.3 `3.1.3` environment remains immutable historical rollback evidence only.
- **Sealed inventory invariance:** `examples/voice_turn_brains/` and the workstation `269901b5d` / `soomfon-control` / archived LACP state are independent of any DSPx rollback; rolling back DSPx never re-wires hardware voice-turn through DSPx or unseals historical candidates.

## 7. Operator decision gate sign-off record (resolved 2026-12-11)

Recorded from explicit operator responses on 2026-12-11 (session `agy-session-a04e1111-b332-450b-8e76-cc65f28cde65`):

- **O1 & O5 — Supersession authority & formal AK8370 retirement:** Approved — `"no backwards compatibility needed."` Authorize creating the successor AK architecture decision, superseding Decision 118, formally retiring AK8370 (`25329`, `25373`; workstation `269901b5d`; LACP `55b6d2b`), and keeping the sealed historical AK4793 archive (`examples/voice_turn_brains/`) untouched while future non-pickle GEPA stays under `AK10193`.
- **O2 — LiteLLM optional extra posture:** Approved — keep `litellm-compat` omitted from the [dspx-core package manifest](../../packages/dspx-core/pyproject.toml) (100% LiteLLM-free, matches landed `1e3bacb0`, no `engine="auto"`).
- **O3 — Frozen 3.3.1 external-owner contracts:** Resolved — `"no backwards compatibility needed."` Historical 3.3.1 contracts (`soomfon_evaluation_*`, `provider_outcome_receipt_*`, `program_foundry_gepa_comparison_jury_*`, `program_oracle_semantic_gate4_contract_v11.py`) carry no backwards-compatibility obligation and may be retired/removed in a dedicated code-cleanup follow-up task.
- **O4 — Controlling review closure path:** Approved — author controlling operator-approved [`2026-12-11-review-dspy-3-5-lm15-cutover-memo.md`](2026-12-11-review-dspy-3-5-lm15-cutover-memo.md) (`review_outcome: ready_for_adr`) reflecting landed `AK10179`/`AK10226`/`AK10227`/`AK10228` evidence and execute the AK decision transitions immediately.

## 8. Executed AK decision record (2026-12-11)

Executed in AK runtime after explicit operator sign-off (Section 7):

- **Created successor decision:** `ak decision create` -> **Decision `204`** (`scope: repo`, `tier: architecture`, `review_mode: operator-approved-evidence-review`, `review_closure_mode: bootstrap_single_track`, `--tasks 10177`).
- **Attached supporting artifacts on Decision `204`:**
  - `problem_brief` -> [migration design package](2026-12-10-dspy-3-5-lm15-soma-migration-design.md)
  - `evidence_note` -> [AK8370 readiness and retirement record](voice-turn-pickle-free-successor-readiness.md)
  - `implementation_plan` -> [migration design package](2026-12-10-dspy-3-5-lm15-soma-migration-design.md)
  - `validation_rollout_rollback` -> [Decision 204 RFC](2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md)
  - `review_memo` (`ready_for_adr`) -> [controlling review memo](2026-12-11-review-dspy-3-5-lm15-cutover-memo.md)
- **Decision `204` transitions:** `decision_pending` (receipt `28378`) -> `adr_required` (`accepted`, receipt `28379`) -> `adr_recorded` ([Decision 204 ADR](../adr/20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md), receipt `28380`) -> `tasks_reevaluation_pending` (receipt `28381`) -> `reevaluate-task 204 10177 --status still_valid --actor operator` (receipt `28382`) -> `unblocked` (`--authority operator`, receipt `28383`).
- **Decision `118` supersession:** `ak decision advance 118 --state superseded --authority role:operator --actor role:operator --superseded-by 204` (receipt `28392`; `passport 118` confirms `superseded_by: 204`, `live_successor: 204`, `needs_disposition: []`).
- **Schema-47 note for future decisions:** `ak decision authorize` uses party identifiers (`role:operator`, `repo:<path>`) and must be invoked *before* advancing a decision to terminal state `unblocked`; because Decision `204` had already reached `unblocked`, operator sign-off is preserved verbatim in Section 7, [`2026-12-11-review-dspy-3-5-lm15-cutover-memo.md`](2026-12-11-review-dspy-3-5-lm15-cutover-memo.md), and AK evidence on `10177`.
