---
summary: "Controlling operator-approved review memo closing architecture review for retiring the AK4793 working-tree seal and removing examples/voice_turn_brains/ under AK10244."
read_when:
  - "Checking review closure or ADR legality for AK10244 removal of examples/voice_turn_brains/."
type: "review"
---

# Review memo: Retire AK4793 working-tree seal and remove `examples/voice_turn_brains/`

## Reviewed artifact

[`2026-12-11-ak4793-seal-retirement-and-voice-turn-brains-removal-rfc.md`](2026-12-11-ak4793-seal-retirement-and-voice-turn-brains-removal-rfc.md)

## Inputs

- Prior architecture decision: AK Decision `204` ([`../adr/20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md`](../adr/20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md))
- AK8370 closure evidence: [`voice-turn-pickle-free-successor-readiness.md`](voice-turn-pickle-free-successor-readiness.md) (AK evidence `25329`, `25373`; workstation `269901b5d`; LACP read-only archive `55b6d2b`, tag `archive/2026-12-lacp-final`)
- Landed DSPy 3.5 + GEPA replacement stack:
  - `AK10193` (`d2d2d3fd`, evidence `25495`, `25496`): pickle-free GEPA JSON state & pure-Python materializer
  - `AK10237` (`c0eff977`, evidence `25508`): extracted `program_snapshot_safety.py`, removed frozen 3.3.1 Soomfon/legacy-pickle runtime code
  - `AK10238` (`90b4f6fa`, evidence `25509`): pinned `gepa@a1c0d033` + full GEPA capabilities + LiteLLM-free `optimize_anything`
  - `AK10243` (`3b4b0b9e`, evidence `25517`): graduated DSPy 3.5 `dspy.RLM` + opt-in sandboxed `dspy.Flex`
- Explicit operator directive on 2026-12-11 (session `agy-session-bb448c2e-f529-4cf4-b062-ebc691ca593b`):
  - Prompt: `"well just upgrade everything with regards to dspy to 3.5.0 get all the updates from changelog. and get rid of historical stuff.f also update gepa! and all the new stuff we get from there... just dont cut any corners!"`
  - Explicit scoping ruling **A1**: `"Remove 3.3.1 Soomfon/auth-lm/legacy-pickle/ReActV2/ProgramOfThought code (extracting snapshot safety into core) + record an explicit AK decision before removing examples/voice_turn_brains/."`
  - Explicit governance ruling **A3**: `"Author scoped AK tasks per wave (coordinating with AK10177), then execute wave-by-wave with full verification (ruff, ty, ubs, heavy-job pytest, source-size ratchet) and AK evidence."`

## Findings

1. **Zero live operational dependency:** Hardware voice-turn runs directly via `soomfon-control` -> Soma (`269901b5d`); LACP is archived read-only (`55b6d2b`); zero code in `packages/`, `scripts/`, `Justfile`, or `.github/` references `examples/voice_turn_brains/`.
2. **Historical evidence remains immutable:** All 1,090 files (last modified `bfcdeec901e1d681fe76e587dbb56175d0c4b071`) remain permanently preserved in git history (`3b4b0b9e`, `15d1b0e8`), and AK evidence rows `AK-4722`, `AK-4725`, `25329`, and `25373` are untouched.
3. **Explicit operator governance satisfied:** Recording a dedicated AK architecture decision and ADR before deleting `examples/voice_turn_brains/` fulfills A1 without silently mutating the AK4793 working-tree seal.

## Outcome

**`ready_for_adr`**

## Legal next move

Record the AK architecture decision, attach lifecycle artifacts and this controlling `review_memo` (`ready_for_adr`), record the ADR (`docs/adr/20261211-retire-ak4793-seal-and-remove-voice-turn-brains.md`), advance to `unblocked`, record schema-47 operator authorization citing A1/A3, execute removal of `examples/voice_turn_brains/` and its two retired 3.3 canary tests under `AK10244`, and run verification.
