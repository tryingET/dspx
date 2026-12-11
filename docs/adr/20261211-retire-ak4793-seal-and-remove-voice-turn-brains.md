---
summary: "Accepted ADR lifting the AK4793 working-tree seal and removing historical DSPy 3.1.3 examples/voice_turn_brains/ artifacts from live main."
read_when:
  - "Checking the governance authorization for removing examples/voice_turn_brains/ under AK10244."
type: "decision"
---

# ADR: Retire AK4793 working-tree seal and remove `examples/voice_turn_brains/`

## Status

**Accepted under AK Decision `206` (amending Decision 204 Clause 7; AK governance receipts `28411`–`28416`, executed under AK10244 on 2026-12-11).**

- **Amends:** Clause 7 working-tree retention rule of AK Decision `204` ([`20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md`](20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md)); all other Decision `204` clauses remain in full effect.
- **RFC:** [`../project/2026-12-11-ak4793-seal-retirement-and-voice-turn-brains-removal-rfc.md`](../project/2026-12-11-ak4793-seal-retirement-and-voice-turn-brains-removal-rfc.md)
- **Controlling review:** [`../project/2026-12-11-review-ak4793-seal-retirement-memo.md`](../project/2026-12-11-review-ak4793-seal-retirement-memo.md) (`ready_for_adr`)
- **Historical git archive anchors:** Pre-removal commit `3b4b0b9e`, last voice-turn commit `bfcdeec901e1d681fe76e587dbb56175d0c4b071`, DSPy 3.3.1 baseline `15d1b0e8`.

## Decision

1. **Retire the AK4793 working-tree retention seal:** Because `AK8370` is formally retired (`25329`, `25373`; workstation `269901b5d`; LACP archived read-only at `55b6d2b`) and the operator explicitly instructed removal of historical DSPy 3.1.3 artifacts (2026-12-11 A1 ruling), `examples/voice_turn_brains/` is removed from the live DSPy 3.5.0 `main` working tree rather than kept checked out.
2. **Remove retired 3.3 canary tests:** Remove `tests/test_voice_turn_brains_dspy_33_canary.py` and `tests/test_voice_turn_brains_dspy_33_remaining_canaries.py`, which exist solely to verify the removed 3.1.3 tree.
3. **Preserve historical immutability in git & AK:** Do not rewrite git history and do not delete or alter historical AK evidence (`AK-4722`, `AK-4725`, `25329`, `25373`). The complete 1,090-file archive remains retrievable from git commit `3b4b0b9e`.
4. **Preserve Decision 204 invariants:** All DSPy 3.5.0 + native `lm15` + zero-`litellm` + pickle-free GEPA + non-authority boundaries from Decision `204` remain binding.

## Consequences

- The live DSPx `main` working tree carries zero DSPy 3.1.3 or 3.3.1 voice-turn pickles, candidates, or canary tests (1,092 historical files removed).
- Recovery of the archived voice-turn tree remains deterministic via `git checkout 3b4b0b9e -- examples/voice_turn_brains/`.
- Package publication, external-owner mutations, and generated-program production activation remain separate owner decision gates.
