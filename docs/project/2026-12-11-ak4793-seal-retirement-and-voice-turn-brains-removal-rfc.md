---
summary: "RFC to retire the AK4793 working-tree seal and remove historical DSPy 3.1.3 examples/voice_turn_brains/ artifacts from the DSPy 3.5.0 main tree."
read_when:
  - "Reviewing or executing AK10244 removal of examples/voice_turn_brains/ and retired 3.3 canary tests."
type: "rfc"
---

# RFC: Retire AK4793 working-tree seal and remove historical `examples/voice_turn_brains/` artifacts

## Problem statement

Decision `204` (`docs/adr/20261211-dspy-3-5-lm15-cutover-and-ak8370-retirement.md`) formally cut DSPx over to `dspy==3.5.0` + native `lm15` + Soma, removed `litellm` and `dspy-ai`, and formally retired `AK8370` after the workstation hardware voice-turn path migrated directly to `soomfon-control` -> Soma (`softwareco/infra/workstation` `269901b5d`) and `local-ai-control-plane` was archived read-only (`55b6d2b`, tag `archive/2026-12-lacp-final`).

However, Clause 7 of Decision `204` kept the 1,090 historical DSPy 3.1.3 files under `examples/voice_turn_brains/` (and its two DSPy 3.3 canary tests: `tests/test_voice_turn_brains_dspy_33_canary.py`, `tests/test_voice_turn_brains_dspy_33_remaining_canaries.py`) in the live working tree under the legacy AK4793 seal.

On 2026-12-11, the operator explicitly directed removal of all historical DSPy 3.1.3 / 3.3.1 debt from the live DSPy 3.5.0 working tree, including recording an explicit AK decision before removing `examples/voice_turn_brains/`.

## Evidence & preservation guarantees

1. **Zero live callers:** AK8370 closed (`AK evidence 25329, 25373`); workstation `269901b5d` has zero references to DSPx or `ai-control-brains.json`; LACP is archived read-only at `55b6d2b` (`archive/2026-12-lacp-final`).
2. **Zero active code references in DSPx:** Static grep confirms zero references to `examples/voice_turn_brains` across `packages/`, `scripts/`, `Justfile`, and `.github/`. Only the two retired 3.3 canary tests reference it.
3. **Immutable historical preservation in git:** All 1,090 files under `examples/voice_turn_brains/` (last touched at `bfcdeec901e1d681fe76e587dbb56175d0c4b071`) remain permanently preserved and recoverable in immutable git history at pre-removal commit `3b4b0b9e` and DSPy 3.3.1 rollback baseline `15d1b0e8`. AK-4722 and AK-4725 remain immutable historical AK evidence.
4. **Pickle-free DSPy 3.5 + GEPA replacement shipped:** Standalone pickle-free GEPA JSON persistence and pure-Python materialization landed under `AK10193` (`d2d2d3fd`, evidence `25495`, `25496`), legacy Soomfon/pickle runtime code was retired under `AK10237` (`c0eff977`, evidence `25508`), `gepa@a1c0d033` capabilities landed under `AK10238` (`90b4f6fa`, evidence `25509`), and graduated DSPy 3.5 RLM + opt-in Flex landed under `AK10243` (`3b4b0b9e`, evidence `25517`).

## Proposed decision

1. Lift the working-tree AK4793 retention requirement from Decision `204` Clause 7 without altering git history or historical AK evidence (`AK-4722`, `AK-4725`, `25329`, `25373`).
2. Remove `examples/voice_turn_brains/` (1,090 historical DSPy 3.1.3 files) and its two retired 3.3 canary tests (`tests/test_voice_turn_brains_dspy_33_canary.py` and `tests/test_voice_turn_brains_dspy_33_remaining_canaries.py`) from the live `main` working tree under `AK10244`.
3. Keep `AK5032` (deferred legacy Soomfon suite) untouched/deferred; do not resurrect any 3.1.3/3.3.1 voice-turn runtime path.

## Validation, rollout, and rollback

- **Validation:** Verify zero broken imports/references across `packages/`, `tests/`, `scripts/`, `Justfile`; pass `ruff`, repo-wide `ty check`, `tests/test_source_size_ratchet.py`, offline pytest suites via `heavy-job`, and `scripts/ci/package-check.sh`.
- **Rollout:** Record explicit AK decision + schema-47 operator authorization referencing the operator's 2026-12-11 A1/A3 directive, remove the paths in a single local commit under `AK10244`, and attach AK verification evidence.
- **Rollback:** Recover the exact archived tree at any time via `git checkout 3b4b0b9e -- examples/voice_turn_brains/ tests/test_voice_turn_brains_dspy_33_canary.py tests/test_voice_turn_brains_dspy_33_remaining_canaries.py` (or rollback full DSPy 3.5 cutover to `15d1b0e8`).
