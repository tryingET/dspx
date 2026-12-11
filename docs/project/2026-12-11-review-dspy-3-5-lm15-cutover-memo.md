---
summary: "Controlling operator-approved review memo closing architecture review for the Decision 118 amendment (DSPy 3.5.0 + native lm15 cutover and formal AK8370 retirement)."
read_when:
  - "Checking review closure or ADR legality for the Decision 118 amendment under AK10177."
type: "review"
---

# Review memo: DSPy 3.5.0 + native `lm15` cutover and formal AK8370 retirement

## Reviewed artifact

[`2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md`](2026-12-11-dspy-3-5-lm15-cutover-and-ak8370-retirement-rfc.md)

## Inputs

- Predecessor decision: AK Decision `118` ([`../adr/20260809-dspy-3-3-typed-lm-hard-cutover.md`](../adr/20260809-dspy-3-3-typed-lm-hard-cutover.md), [`2026-08-09-dspy-3-3-typed-lm-hard-cutover-rfc.md`](2026-08-09-dspy-3-3-typed-lm-hard-cutover-rfc.md))
- Migration design package: [`2026-12-10-dspy-3-5-lm15-soma-migration-design.md`](2026-12-10-dspy-3-5-lm15-soma-migration-design.md) (`deeea972`)
- AK8370 closure and retirement record: [`voice-turn-pickle-free-successor-readiness.md`](voice-turn-pickle-free-successor-readiness.md) (`bc99caac`, `54df4e00`, `7ba8bc5a`; AK evidence `25329`, `25373`; workstation cutover `269901b5d`; LACP archival `55b6d2b`, tag `archive/2026-12-lacp-final`)
- Landed DSPy 3.5.0 cutover and stabilization commits with recorded AK evidence:
  - `AK10170` (`1e3bacb0`, evidence `25372`): `dspy==3.5.0`, `gepa==0.1.4`, native `DSPxLM15Engine`, `create_soma()`, removal of `litellm`/`dspy-ai`, clean wheel/SBOM `package-check.sh` pass
  - `AK10173` (`7b582a33`, evidence `25375`): full test migration off `dspy.core.types` to `dspy.lm15` and image/async boundary fixes
  - `AK10175` (`d6db5ef2`, evidence `25377`): `cache=False` in `provider_registry`, `lm15` error-code unwrapping, replay/monorepo/module-synthesis checks pass
  - `AK10176` (`a95ec8e6`, evidence `25460`, `25461`, `25462`): fail-closed retirement of `ProgramOfThought` materialization on DSPy 3.5
  - `AK10179` (`fee7baca`, evidence `25464`, `25465`, `25470`): `optimize_service.py` extraction and ratchet compliance
  - `AK10226` (`7c376a13`, evidence `25475`, `25477`, `25478`): `ci-quality` format/`ty` fixes, `LMTransportError` unwrapping, auth-lm/soomfon/Oracle backend fixes, LOC trims
  - `AK10227` (`8002416f`, evidence `25484`, `25489`, `25490`): 23 image custody/privacy/live-route/S15/S51 fixes (719 + 88 tests green) and `<= 500` LOC trims
  - `AK10228` (`846b2982`, evidence `25491`, `25492`, `25493`): 9 program runtime/replay/semantic-benchmark/direct-run fixes (181 + 68 tests green) and LOC trims
- Explicit operator decision-gate sign-off recorded on 2026-12-11 (session `agy-session-a04e1111-b332-450b-8e76-cc65f28cde65`):
  - **O1 & O5 (supersession & AK8370 retirement):** `"no backwards compatibility needed."`
  - **O2 (optional LiteLLM extra):** `"(Recommended) Keep litellm-compat omitted from dspx-core/pyproject.toml (100% LiteLLM-free, matches landed 1e3bacb0)"`
  - **O3 (frozen 3.3.1 external-owner contracts):** `"no backwards compatibility needed."`
  - **O4 (review closure & AK execution):** `"(Recommended) Author a controlling operator-approved review_memo (ready_for_adr) reflecting landed AK10226/AK10227/AK10228 evidence and execute the AK decision transitions now"`

## Findings

1. **Decision 118 safety invariants hold under DSPy 3.5.0 + native `lm15`:** Transport providers remain DSPx-owned ports without DSPy inheritance; `DSPyTypedLMAdapter(BaseLM)` remains the sole DSPy subclass, delegating through `DSPxLM15Engine` and `_RefusingAsyncLM15Engine` with `num_retries=0`, `cache=False`, pre-effect fail-closed rejection, terminal `EFFECT_INDETERMINATE` latching, and secret-free state/copy.
2. **Packaging and lock hygiene are clean:** Base `dspx-core` pins exact `dspy==3.5.0` (upstream `gepa==0.1.4`) under `exclude-newer = "2026-12-10T23:59:59Z"`, removes `litellm` and `dspy-ai` (25 transitive packages dropped), enforces `PackageNotFoundError` for `litellm`, `dspy-ai`, and `tryinget-dspy-lm-auth`, and keeps `litellm-compat` omitted per operator decision O2.
3. **Post-cutover stabilization tasks are closed:** `AK10179`, `AK10226`, `AK10227`, and `AK10228` have all completed `done` on `main` with recorded AK evidence. Full offline CI shards and owner-admitted `just verify-full` remain separate release-readiness verification steps, and standalone pickle-free GEPA persistence/materialization remains tracked separately under `AK10193`.
4. **No backwards compatibility obligation for 3.3.1 / legacy contracts:** Per explicit operator ruling (O1, O3), DSPx carries no backwards-compatibility obligation for DSPy 3.3.1, `litellm`, `dspy-ai`, or historical 3.3.1 external-owner contracts (`soomfon_evaluation_*`, `provider_outcome_receipt_*`, `program_foundry_gepa_comparison_jury_*`, `program_oracle_semantic_gate4_contract_v11.py`), which are approved for retirement/removal in a dedicated follow-up code-cleanup slice.
5. **AK8370 is formally retired:** Workstation `269901b5d` (`soomfon-control` -> Soma) and LACP read-only archival (`55b6d2b`, `archive/2026-12-lacp-final`) eliminated all live callers of `ai-control-brains.json` (`25329`, `25373`), permanently retiring the DSPx voice-turn successor requirement while leaving the sealed historical AK4793 archive (`examples/voice_turn_brains/`) untouched.

## Outcome

**`ready_for_adr`**

## Legal next move

Create the successor AK architecture decision, attach all required lifecycle artifacts including this controlling `review_memo` (`ready_for_adr`), advance through `adr_recorded` and `unblocked`, record explicit schema-47 operator authorization (`ak decision authorize`), supersede Decision `118`, synchronize the checked-in ADR/RFC status projections, and complete `AK10177`. This memo does not authorize package publication, external-owner mutation, or production activation.
