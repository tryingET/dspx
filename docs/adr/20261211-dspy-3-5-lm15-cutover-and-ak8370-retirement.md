---
summary: "Draft ADR amending Decision 118 for the DSPy 3.5.0 + native lm15 cutover (litellm/dspy-ai removed), Soma local workbench, and formal AK8370 retirement."
read_when:
  - "Changing DSPx providers, lm15 Engine integration, DSPy dependency pins, or voice-turn historical artifact boundaries."
  - "Reviewing or authorizing the supersession of Decision 118 under AK10177."
type: "decision"
---

# ADR: DSPy 3.5.0 + native `lm15` cutover and formal AK8370 retirement (Decision 118 amendment)

## Status

**Proposed (Draft — awaiting operator decision gate and AK supersession of Decision 118 under AK10177).**

- **Current runtime authority:** AK Decision 118 ([`20260809-dspy-3-3-typed-lm-hard-cutover.md`](20260809-dspy-3-3-typed-lm-hard-cutover.md)) remains `accepted` / `unblocked` until the operator authorizes a successor AK decision and advances Decision 118 to `superseded`.
- **Proposed RFC & AK execution runbook:** [`../project/2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md`](../project/2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md).
- **Migration design package:** [`../project/2026-12-10-dspy-3-5-lm15-soma-migration-design.md`](../project/2026-12-10-dspy-3-5-lm15-soma-migration-design.md) (`deeea972`).
- **AK8370 closure and retirement record:** [`../project/voice-turn-pickle-free-successor-readiness.md`](../project/voice-turn-pickle-free-successor-readiness.md) (`54df4e00`; AK evidence `25329`, `25373`).
- **Controlling review:** Pending operator/independent readiness review (`review_outcome: ready_for_adr` required before recording this ADR in AK).

## Context

Decision 118 (`2026-08-09`) established DSPx's typed provider architecture on DSPy `3.3.0` (`dspy==3.3.0`, `dspy-ai==3.3.0`, later `3.3.1` + `litellm==1.82.1` + `gepa==0.1.4`) using `DSPyTypedLMAdapter(dspy.BaseLM)` with `forward_contract = "typed_lm"` over `dspy.core.types`. It also explicitly required amending the decision before dropping `dspy-ai` or changing the exact pinned dependency contract.

DSPy `3.5.0` replaced `dspy.core.types` and `BaseLM.forward()` custom hooks with its native `dspy.lm15` Engine contract (`complete(Request) -> Response`), moved `litellm` out of core `dspy` requirements, removed `ProgramOfThought`, and switched default adapter behavior to `XMLAdapter`. In parallel, the workstation hardware voice-turn path left LACP and DSPx completely (`softwareco/infra/workstation` `269901b5d` direct OpenDeck->Soma cutover; OpenDeck replaced by `soomfon-control`; `local-ai-control-plane` archived read-only at `55b6d2b`, tag `archive/2026-12-lacp-final`), closing AK8370 (`25329`, `25373`) with zero live callers of `ai-control-brains.json`.

DSPx now operates as an offline DSPy workbench on **DSPy 3.5.0 + native `lm15` + Soma** (`1e3bacb0`, `7b582a33`, `d6db5ef2`, `a95ec8e6`), requiring a formal successor architecture decision in AK to supersede Decision 118's 3.3-era clauses and codify AK8370 retirement.

## Decision

Upon operator authorization and AK supersession of Decision 118, DSPx adopts the following amended architecture rules:

1. **Preserve Decision 118's core boundary invariants:** Transport providers (`StubProvider`, `OpenAICompatibleProvider`) remain DSPx-owned ports with no DSPy inheritance; `DSPyTypedLMAdapter(BaseLM)` remains the sole DSPy subclass; DSPx `ProviderRequest`/`ProviderResult`/`EffectDisposition` remain nominally distinct and authoritative; unsupported typed features reject fail-closed before effects; `EFFECT_INDETERMINATE` remains terminal and non-retryable (`num_retries=0`); `MultiProviderLM` remains deleted; state/copy stay secret-free.
2. **Exact DSPy 3.5.0 dependency pin and removal of `litellm` / `dspy-ai`:** Pin `dspy==3.5.0` (with upstream-resolved `gepa==0.1.4`) under immutable cutoff `exclude-newer = "2026-12-10T23:59:59Z"` (`uv.lock` SHA-256 `ac959fc772284950b7807a40f25e33135ecfcefe4a7f57da35ed0e6d06a25ca7`). Remove `litellm` and `dspy-ai` from `dspx-core` dependencies, forbid `engine="auto"` fallback, and enforce `PackageNotFoundError` for `litellm`, `dspy-ai`, and `tryinget-dspy-lm-auth` in `scripts/ci/package-check.sh`. Keep `litellm-compat` omitted from the [dspx-core package manifest](../../packages/dspx-core/pyproject.toml) unless separately authorized by the operator.
3. **Native `lm15` Engine contract and explicit cache/error custody:** `DSPyTypedLMAdapter` wires `engine=DSPxLM15Engine(self)` and `async_engine=_RefusingAsyncLM15Engine(self)` over `dspy.lm15` types (`Request`, `Response`, `Message`, `TextPart`, `ImagePart`, `TransportError`, `UnsupportedFeatureError`), explicitly refuses async invocation in both `acall` and `aforward`, sets `cache=False` in `provider_registry.create` and `create_from_env` to disable DSPy 3.5 disk caching (AK10175 `d6db5ef2`), and unwraps `EffectDisposition` codes across `__cause__`/`__context__` chains in runtime and replay surfaces.
4. **Allowlisted provider matrix and Soma local workbench:** Retain explicit allowlist `("stub", "openai-compatible")` with `provider_registry.create_soma()` targeting workstation loopback `http://127.0.0.1:1200/v1` and LLM alias `baseline-text` ([`voice-turn-routing.md`](../project/voice-turn-routing.md)), enforcing IP-literal loopback validation, `DSPX_POLICY_ALLOW_NETWORK_MUTATE=1` opt-in, exact model-echo checks, zero retries, and terminal indeterminate latching.
5. **Image privacy re-baseline and `ProgramOfThought` retirement:** `image_privacy.py` verifies `dspy==3.5.0` and DSPy 3.5 `lm15` / engine / adapter internals and runs pre-snapshot `image_request_from_lm` checks before `BaseLM.__call__`. `ProgramOfThought` topology materialization is formally retired fail-closed on DSPy 3.5 (AK10176 `a95ec8e6`).
6. **Frozen 3.3.1 historical external-owner contracts:** `soomfon_evaluation_*`, `provider_outcome_receipt_*`, `program_foundry_gepa_comparison_jury_*`, and `program_oracle_semantic_gate4_contract_v11.py` remain frozen historical 3.3.1 contract evidence verified via mocked/injected metadata without requiring live `dspy==3.3.1`, `dspy-ai`, or `litellm`.
7. **Formal AK8370 retirement and permanent AK4793 seal:** Formally retire the AK8370 voice-turn successor requirement (closed 2026-12-10, AK evidence `25329`, `25373`; workstation `269901b5d`; LACP archived read-only at `55b6d2b`, tag `archive/2026-12-lacp-final`). All six historical DSPy 3.1.3 optimized candidates and the 469-entry AK4793 inventory (`examples/voice_turn_brains/`) remain permanently sealed and untouched.
8. **Pickle-free GEPA exclusion preserved and decoupled:** Pickle-backed GEPA whole-program artifacts remain excluded from the trusted-local production matrix. Future non-pickle GEPA state persistence and pure-Python candidate materialization are tracked independently in **AK10193** and do not gate this decision or AK8370 retirement. AK-4722 and AK-4725 remain immutable historical evidence.

## Consequences

- Base `dspx-core` drops `litellm`, `dspy-ai`, and 25 transitive packages while keeping a single audited `dspy.lm15` Engine boundary.
- DSPx's runtime posture is explicitly an offline DSPy 3.5 + `lm15` + Soma workbench, decoupled from the synchronous hardware voice-turn path now owned directly by `soomfon-control` + Soma.
- No compatibility bridge with DSPy 3.3.x (`dspy.core.types`) or 3.1.3 remains in shipped source; `15d1b0e8` (3.3.1) and the pre-3.3 3.1.3 archive serve as rollback/historical evidence only.
- `ProgramOfThought` topology materialization is unavailable on DSPy 3.5 unless a future decision introduces a supported replacement primitive.
- Release, package publication, live-provider quality validation, and generated-program production activation remain separate owner decision gates.

## Verification obligations

- Exact `dspy==3.5.0`, `gepa==0.1.4`, and `uv.lock` identity plus `PackageNotFoundError` for `litellm`, `dspy-ai`, and `tryinget-dspy-lm-auth` in clean installed-wheel verification (`scripts/ci/package-check.sh`, recorded in AK evidence `25372`).
- Typed `lm15` Engine, provider registry, Soma mock-transport, pre-effect rejection, async refusal, indeterminate latching, image-privacy, and GEPA 0.1.4 test suites green (`25372`, `25375`, `25377`, `25460`–`25462`).
- Replay provenance, monorepo boundary, and module-synthesis quality checks passing (`25377`).
- Permanent seal verified on `examples/voice_turn_brains/` (`25329`, `25373`).
- **Carried post-cutover stabilization obligations:** completion of `AK10226` (ci-quality / auth-lm / soomfon BaseLM / Oracle semantic backend + LOC ratchet), `AK10227` (image custody/privacy/live-route shards + LOC ratchets), `AK10228` (program runtime/replay/semantic-benchmark shards + LOC ratchets), and `AK10179` closeout before declaring `just verify-full` or release readiness green.
- Controlling architecture readiness review (`review_memo` with `ready_for_adr`) and explicit operator decision-gate authorization before superseding Decision 118 in AK.

## Rollback

Never mix DSPy `3.3.1` and `3.5.0` source or lock generations. For a full rollback, revert the DSPy 3.5.0 cutover and 3.5-only stabilization commits as a unit to the `15d1b0e8` (`dspy==3.3.1` / `dspy-ai==3.3.1` / `litellm==1.82.1`, `exclude-newer = "2026-08-21T23:59:59Z"`) commitment baseline, restore host `.venv` with `uv sync --frozen`, verify `just check` and `scripts/ci/package-check.sh`, and quarantine 3.5-bound caches/artifacts while keeping all historical receipts intact. Rollback never modifies `examples/voice_turn_brains/` or re-attaches hardware voice-turn to DSPx.

## Operator decision gate boundary

This draft ADR authorizes **no** AK state transition, package release, or production activation by itself. Execute the exact AK decision creation, artifact attachment, review closure, schema-47 authorization, and Decision 118 supersession commands in [`../project/2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md#8-exact-ak-decision-execution-runbook-do-not-run-without-operator-sign-off`](../project/2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md) only after explicit operator sign-off on items O1–O5.
