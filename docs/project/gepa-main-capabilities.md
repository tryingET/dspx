---
summary: "Design and operating contract for DSPx's pinned gepa-ai/gepa@a1c0d033 (main) capabilities."
read_when:
  - "Using or modifying GEPA merge, frontier/selection, stoppers, ComBEE reflection, reflective_dataset_enricher, resumable checkpoints, or optimize_anything."
type: "reference"
---

# GEPA Main (`a1c0d033`) Capabilities in DSPx

DSPx pins `gepa-ai/gepa` at commit `a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47` (version `0.1.4`, zero mandatory dependencies, zero `litellm`) via `[tool.uv.sources]` in `pyproject.toml` alongside `dspy==3.5.0`.

## Wheel Portability & SBOM Honesty

- `packages/dspx-core/pyproject.toml` declares PEP 508 `gepa>=0.1.4,<0.2.0` (without a direct git URL, which PyPI and `twine` reject and which `core_release_environment_sbom.py` forbids in wheel metadata).
- The workspace root `pyproject.toml` (`[tool.uv.sources]`) and `uv.lock` pin exact commit `a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47`.
- `scripts/ci/package-check.sh` verifies that every git-pinned dependency in `uv.lock` (including `gepa`) has matching PEP 610 `direct_url.json` `vcs_info.commit_id` in both Core and Forge clean installs.
- `scripts/ci/core_release_environment_sbom.py` inspects PEP 610 `direct_url.json` and emits honest CycloneDX 1.6 VCS PURLs (`pkg:github/gepa-ai/gepa@a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47`) with canonical `dspx:vcs:{type,url,commit-id}` properties and VCS-bound `serialNumber` rather than misreporting git-sourced distributions as `pkg:pypi/gepa@0.1.4`.
- If a standalone `dspx-core` wheel is installed outside the locked workspace against PyPI `gepa==0.1.4`, base GEPA optimization remains compatible while GEPA main-only features (`combee`, `stateless_reflection_lm`, `reflective_dataset_enricher`, `write_agent_state`, `optimize_anything`, and any main-only stopper) fail closed via `require_gepa_main_capability(...)` with actionable install guidance (`gepa @ git+https://github.com/gepa-ai/gepa.git@a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47`).

## Exposed Capabilities

1. **Merge & Pareto Controls (`GEPAMergeConfig`, `GEPAFrontierConfig`)**
   - Explicit `use_merge`, `max_merge_invocations` (`0..64`), `merge_val_overlap_floor` (`1..256`).
   - Full `frontier_type` (`instance` | `objective` | `hybrid` | `cartesian`), `candidate_selection_strategy` (`pareto` | `current_best` | `epsilon_greedy` | `top_k_pareto`), `val_evaluation_policy`, and split-namespaced `cache_evaluation` (prevents trainset-to-valset rollout leakage).
2. **Additive Early Stoppers (`GEPAStopperConfig`)**
   - `no_improvement_patience` (`NoImprovementStopper`), `score_threshold` (`ScoreThresholdStopper`), monotonic `timeout_seconds` (`TimeoutStopCondition`), `max_tracked_candidates`, and `max_candidate_proposals`, composed cleanly alongside GEPA's metric budget.
3. **ComBEE Parallel Scan Reflection (`GEPAReflectionConfig`)**
   - `mode="combee"` wraps DSPx's `TerminalGEPAReflectionLM` via `DSPxReflectionCallable` (zero LiteLLM) in `ComBEEReflectionLM` with bounded `combee_duplication_factor`, `combee_batch_reflection`, and optional validated templates.
   - `GEPAReceiptCallback` counts `combee_proposals`, `merge_attempts`, `merge_accepted`, `merge_rejected`, `pareto_front_updates`, `state_saves`, and `evaluation_skips` without retaining raw payloads.
4. **Reflective Dataset Enrichment (`reflective_dataset_enricher`)**
   - Built-in deterministic `score-summary` (`ScoreSummaryEnricher`), trusted program module hook `program-hook` (`enrich_reflective_dataset`), or direct Python callable.
5. **Custody-Verified Resumable `run_dir` + Pickle-Free Warm-Start (`GEPACheckpointConfig`)**
   - Canonical optimizer output in `out_dir` remains 100% pickle-free (`gepa_state.json`, schema `dspx-gepa-state-v1`).
   - `resume_from_state` warm-starts a student module directly from a verified pickle-free `gepa_state.json` directory.
   - Segregated `run_dir` checkpoints (disjoint from `out_dir` and `program_path`, non-symlink, `use_cloudpickle=False`, optional `write_agent_state=True`) fail closed on pre-existing unreceipted or tampered `gepa_state.bin`, requiring a matching `0o600` `dspx_checkpoint_receipt.json` (SHA-256 + program/train hashes + schema-version guard) before `resume=True`.
6. **LiteLLM-Free `optimize_anything` (`dspx.services.optimize_gepa_anything` + `dspx optimize anything`)**
   - Supports single-task, multi-task, generalization + held-out `test_set`, seeded (`str` / `dict[str, str]`), seedless, `evaluator`, and `batch_evaluator`.
   - Provides both `engine="gepa"` (`GepaEngine` over `DSPxReflectionCallable` / ComBEE) and `engine="best_of_n"` (`DSPxBestOfNEngine`, LiteLLM-free), persisting advisory local JSON artifacts (`optimize_anything_state.json` + `manifest.json`).
