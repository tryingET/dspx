# summary: "LiteLLM-free DSPx adapter for GEPA optimize_anything (GepaEngine + DSPxBestOfNEngine) with pickle-free artifacts."
# read_when:
#   - "Changing optimize_anything execution, engine wiring, batch evaluators, or trusted evaluator module loading."

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
from typing import Any, cast

from dspx.services.gepa_checkpoint_custody import (
    DSPxReflectionCallable,
    finalize_gepa_checkpoint_receipt,
    installed_gepa_git_rev,
    prepare_gepa_run_dir,
    require_gepa_main_capability,
)
from dspx.services.gepa_proposal_policy import (
    GEPAProposalConfig,
    GEPAReceiptCallback,
    TerminalGEPAReflectionLM,
    _GEPAReflectionProviderAbort,
)
from dspx.services.gepa_search_policy import GEPASearchConfig
from dspx.services.optimize_gepa_anything_engines import (
    OPTIMIZE_ANYTHING_STATE_FILENAME,
    OPTIMIZE_ANYTHING_STATE_SCHEMA,
    DSPxBestOfNEngine,
    OptimizeAnythingEngineName,
    persist_optimize_anything_artifacts,
    sanitize_metadata,
)
from dspx.services.optimize_gepa_evaluation import suppress_leaked_tqdm_monitor
from dspx.services.optimize_gepa_manifest import distribution_version
from dspx.services.optimize_gepa_program import _import_program_module

OPTIMIZE_ANYTHING_ENGINES = frozenset({"gepa", "best_of_n"})

__all__ = [
    "DSPxBestOfNEngine",
    "OPTIMIZE_ANYTHING_STATE_FILENAME",
    "OPTIMIZE_ANYTHING_STATE_SCHEMA",
    "OptimizeAnythingResult",
    "run_optimize_anything",
    "run_optimize_anything_from_module",
]


@dataclass(frozen=True)
class OptimizeAnythingResult:
    """Deterministic result from a DSPx-governed GEPA optimize_anything run."""

    engine: OptimizeAnythingEngineName
    best_candidate: str | dict[str, str]
    best_score: float
    total_evals: int
    candidate_count: int
    reflection_provider: str
    out_dir: Path | None
    metadata: dict[str, Any]
    checkpoint_receipt: dict[str, Any] | None = None


def _build_gepa_engine_config(
    *,
    reflection_callable: DSPxReflectionCallable,
    proposal_config: GEPAProposalConfig,
    search_config: GEPASearchConfig,
    receipt_callback: GEPAReceiptCallback,
    seed: int,
    max_concurrency: int,
    run_dir: Path,
    reflective_dataset_enricher: Any | None,
    perfect_score: float | None = None,
) -> dict[str, Any]:
    from gepa.gepa_launcher import EngineConfig, MergeConfig, ReflectionConfig

    proposal_kwargs = proposal_config.to_gepa_kwargs()
    reflection_strategy: Any | None = None
    if search_config.reflection.mode == "combee":
        require_gepa_main_capability("combee")
        from gepa.proposer.reflective_mutation.combee import ComBEEReflectionLM

        reflection_strategy = ComBEEReflectionLM(
            lm=reflection_callable,
            reflection_prompt_template=search_config.reflection.reflection_prompt_template,
            aggregation_prompt_template=search_config.reflection.combee_aggregation_prompt_template,
            duplication_factor=search_config.reflection.combee_duplication_factor,
            batch_reflection=search_config.reflection.combee_batch_reflection,
        )

    enricher = search_config.resolve_dataset_enricher(
        custom_enricher=reflective_dataset_enricher
    )
    callbacks: list[Any] = [receipt_callback]
    if search_config.checkpoint.write_agent_state:
        from gepa.core.callbacks import ReflectiveDatasetDumpCallback

        callbacks.append(ReflectiveDatasetDumpCallback(str(run_dir)))

    engine_cfg = EngineConfig(
        run_dir=str(run_dir),
        seed=seed,
        display_progress_bar=False,
        raise_on_exception=True,
        use_cloudpickle=False,
        track_best_outputs=False,
        val_evaluation_policy=search_config.frontier.val_evaluation_policy,
        candidate_selection_strategy=search_config.frontier.candidate_selection_strategy,
        frontier_type=search_config.frontier.frontier_type,
        acceptance_criterion=cast(Any, proposal_kwargs["acceptance_criterion"]),
        parallel=max_concurrency > 1,
        max_workers=max_concurrency,
        cache_evaluation=search_config.frontier.cache_evaluation,
        sampling_strategy=cast(Any, proposal_kwargs["sampling_strategy"]),
        selection_strategy=cast(Any, proposal_kwargs["selection_strategy"]),
        write_agent_state=search_config.checkpoint.write_agent_state,
    )
    reflection_cfg = ReflectionConfig(
        skip_perfect_score=bool(
            search_config.reflection.skip_perfect_score and perfect_score is not None
        ),
        perfect_score=perfect_score,
        reflection_strategy=reflection_strategy,
        reflection_minibatch_size=search_config.reflection.reflection_minibatch_size,
        module_selector=search_config.reflection.component_selector,
        reflection_lm=reflection_callable,
        reflection_prompt_template=search_config.reflection.reflection_prompt_template,
        reflective_dataset_enricher=enricher,
    )
    merge_cfg = (
        MergeConfig(
            max_merge_invocations=search_config.merge.max_merge_invocations,
            merge_val_overlap_floor=search_config.merge.merge_val_overlap_floor,
        )
        if search_config.merge.use_merge
        else None
    )
    return {
        "engine": engine_cfg,
        "reflection": reflection_cfg,
        "merge": merge_cfg,
        "callbacks": callbacks,
        "stop_callbacks": search_config.stoppers.build_stoppers() or None,
    }


def run_optimize_anything(
    seed_candidate: str | dict[str, str] | None = None,
    *,
    evaluator: Callable[..., Any] | None = None,
    batch_evaluator: Callable[..., Any] | None = None,
    dataset: Sequence[Any] | None = None,
    valset: Sequence[Any] | None = None,
    test_set: Sequence[Any] | None = None,
    objective: str | None = None,
    background: str | None = None,
    engine: OptimizeAnythingEngineName = "gepa",
    reflection_provider: str | None = None,
    max_evals: int = 20,
    max_concurrency: int = 1,
    max_n: int | None = None,
    stop_at_score: float | None = None,
    perfect_score: float | None = None,
    seed: int = 0,
    proposal_config: GEPAProposalConfig | None = None,
    search_config: GEPASearchConfig | None = None,
    reflective_dataset_enricher: Any | None = None,
    out_dir: Path | None = None,
) -> OptimizeAnythingResult:
    """Run GEPA optimize_anything over DSPx's typed LM layer with zero LiteLLM."""

    require_gepa_main_capability("optimize_anything")
    from gepa.optimize_anything import OptimizeAnythingConfig, optimize_anything
    from dspx.provider_runtime import provider_metadata_from_instance
    from dspx.services.optimize_service import (
        _close_optimizer_provider,
        _resolve_optimizer_provider,
    )

    if engine not in OPTIMIZE_ANYTHING_ENGINES:
        raise ValueError(
            f"unsupported optimize_anything engine: {engine!r} (expected gepa or best_of_n)"
        )
    if evaluator is None and batch_evaluator is None:
        raise ValueError("Provide evaluator, batch_evaluator, or both")
    if type(max_evals) is not int or max_evals < 1 or max_evals > 100_000:
        raise ValueError("max_evals must be an integer between 1 and 100000")
    if type(max_concurrency) is not int or max_concurrency < 1 or max_concurrency > 32:
        raise ValueError("max_concurrency must be an integer between 1 and 32")
    if seed_candidate is None and not (objective and objective.strip()):
        raise ValueError("seedless mode (seed_candidate=None) requires objective")

    effective_proposal = proposal_config or GEPAProposalConfig()
    effective_search = search_config or GEPASearchConfig()
    gepa_version = distribution_version("gepa")
    gepa_git_rev = installed_gepa_git_rev()

    checkpoint_ctx: dict[str, Any] | None = None
    if effective_search.checkpoint.run_dir is not None:
        if out_dir is None:
            raise ValueError("checkpoint run_dir requires out_dir to be specified")
        checkpoint_ctx = prepare_gepa_run_dir(
            run_dir=Path(effective_search.checkpoint.run_dir),
            out_dir=Path(out_dir),
            program_path=None,
            train_path=None,
            resume=effective_search.checkpoint.resume,
            gepa_version=gepa_version,
        )

    reflection_lm = _resolve_optimizer_provider(reflection_provider)
    try:
        provider_name = reflection_provider or os.getenv("DSPX_PROVIDER", "stub")
        reflection_meta = provider_metadata_from_instance(
            str(provider_name), reflection_lm
        )
        terminal_lm = TerminalGEPAReflectionLM(reflection_lm)
        reflection_callable = DSPxReflectionCallable(terminal_lm)
        receipt_callback = GEPAReceiptCallback()

        with tempfile.TemporaryDirectory(prefix="dspx-oa-") as tmp_root:
            tmp_path = Path(tmp_root)
            server_out_dir = tmp_path / "eval_server"
            effective_run_dir = (
                cast(Path, checkpoint_ctx["run_dir"])
                if checkpoint_ctx is not None
                else tmp_path / "gepa_state"
            )
            if engine == "gepa":
                engine_cfg = _build_gepa_engine_config(
                    reflection_callable=reflection_callable,
                    proposal_config=effective_proposal,
                    search_config=effective_search,
                    receipt_callback=receipt_callback,
                    seed=seed,
                    max_concurrency=max_concurrency,
                    run_dir=effective_run_dir,
                    reflective_dataset_enricher=reflective_dataset_enricher,
                    perfect_score=(
                        perfect_score if perfect_score is not None else stop_at_score
                    ),
                )
                oa_config = OptimizeAnythingConfig(
                    engine="gepa",
                    max_evals=max_evals,
                    max_concurrency=max_concurrency,
                    output_dir=server_out_dir,
                    run_dir=str(effective_run_dir),
                    stop_at_score=stop_at_score,
                    sandbox=True,
                    engine_config=engine_cfg,
                )
            else:
                bon_engine = DSPxBestOfNEngine(
                    lm=reflection_callable,
                    max_n=max_n,
                    stop_at_score=stop_at_score,
                )
                oa_config = OptimizeAnythingConfig(
                    engine=cast(Any, bon_engine),
                    max_evals=max_evals,
                    max_concurrency=max_concurrency,
                    output_dir=server_out_dir,
                    stop_at_score=stop_at_score,
                    sandbox=True,
                )

            try:
                with suppress_leaked_tqdm_monitor():
                    gepa_result = optimize_anything(
                        seed_candidate,
                        evaluator=evaluator,
                        batch_evaluator=batch_evaluator,
                        dataset=list(dataset) if dataset is not None else None,
                        valset=list(valset) if valset is not None else None,
                        objective=objective,
                        background=background,
                        test_set=list(test_set) if test_set is not None else None,
                        config=oa_config,
                    )
            except _GEPAReflectionProviderAbort as abort:
                raise abort.error from None

        checkpoint_receipt: dict[str, Any] | None = None
        if checkpoint_ctx is not None:
            checkpoint_receipt = finalize_gepa_checkpoint_receipt(
                run_dir=cast(Path, checkpoint_ctx["run_dir"]),
                program_sha256=None,
                train_sha256=None,
                gepa_version=gepa_version,
                gepa_git_rev=gepa_git_rev,
                write_agent_state=effective_search.checkpoint.write_agent_state,
                resumed=bool(checkpoint_ctx["resumed"]),
                prior_receipt_sha256=checkpoint_ctx["prior_receipt_sha256"],
            )

        best_candidate: str | dict[str, str] = gepa_result.best_candidate
        if isinstance(best_candidate, dict) and not isinstance(seed_candidate, dict):
            best_candidate = next(iter(best_candidate.values()), "")
        scores = list(getattr(gepa_result, "val_aggregate_scores", []) or [])
        best_idx = getattr(gepa_result, "best_idx", 0)
        best_score = (
            float(scores[best_idx])
            if isinstance(best_idx, int) and 0 <= best_idx < len(scores)
            else 0.0
        )
        total_evals = int(getattr(gepa_result, "eval_server_calls", 0) or 0)
        metadata = sanitize_metadata(getattr(gepa_result, "metadata", None) or {})
        metadata["event_counts"] = receipt_callback.to_manifest()
        candidate_count = len(getattr(gepa_result, "candidates", []) or [])

        if out_dir is not None:
            persist_optimize_anything_artifacts(
                out_dir=Path(out_dir),
                engine=engine,
                gepa_result=gepa_result,
                best_candidate=best_candidate,
                best_score=best_score,
                total_evals=total_evals,
                reflection_metadata=reflection_meta,
                proposal_manifest=effective_proposal.to_manifest(),
                search_manifest=effective_search.to_manifest(),
                event_counts=receipt_callback.to_manifest(),
                metadata=metadata,
                checkpoint_receipt=checkpoint_receipt,
                objective=objective,
                seed=seed,
                max_evals=max_evals,
            )

        return OptimizeAnythingResult(
            engine=engine,
            best_candidate=best_candidate,
            best_score=best_score,
            total_evals=total_evals,
            candidate_count=candidate_count,
            reflection_provider=str(reflection_meta["provider"]),
            out_dir=Path(out_dir) if out_dir is not None else None,
            metadata=metadata,
            checkpoint_receipt=checkpoint_receipt,
        )
    finally:
        _close_optimizer_provider(reflection_lm)


def run_optimize_anything_from_module(
    *,
    evaluator_module: Path,
    seed_candidate: str | dict[str, str] | None = None,
    objective: str | None = None,
    background: str | None = None,
    engine: OptimizeAnythingEngineName = "gepa",
    reflection_provider: str | None = None,
    max_evals: int = 20,
    max_concurrency: int = 1,
    max_n: int | None = None,
    stop_at_score: float | None = None,
    perfect_score: float | None = None,
    seed: int = 0,
    proposal_config: GEPAProposalConfig | None = None,
    search_config: GEPASearchConfig | None = None,
    out_dir: Path | None = None,
) -> OptimizeAnythingResult:
    """Load a trusted evaluator module (DSPX_TRUSTED_PROGRAM_ROOTS) and run optimize_anything."""

    mod = _import_program_module(Path(evaluator_module))
    eval_fn = getattr(mod, "evaluate", None)
    batch_fn = getattr(mod, "evaluate_batch", None)
    if not callable(eval_fn) and not callable(batch_fn):
        raise RuntimeError(
            "Evaluator module must export callable evaluate(...) and/or evaluate_batch(...)"
        )
    resolved_seed = seed_candidate
    if resolved_seed is None:
        seed_hook = getattr(mod, "seed_candidate", None)
        if callable(seed_hook):
            resolved_seed = seed_hook()

    def _optional_sequence(name: str) -> Sequence[Any] | None:
        hook = getattr(mod, name, None)
        if hook is None:
            return None
        val = hook() if callable(hook) else hook
        return list(val) if val is not None else None

    enricher_hook = getattr(mod, "enrich_reflective_dataset", None)
    return run_optimize_anything(
        resolved_seed,
        evaluator=eval_fn if callable(eval_fn) else None,
        batch_evaluator=batch_fn if callable(batch_fn) else None,
        dataset=_optional_sequence("dataset"),
        valset=_optional_sequence("valset"),
        test_set=_optional_sequence("test_set"),
        objective=objective,
        background=background,
        engine=engine,
        reflection_provider=reflection_provider,
        max_evals=max_evals,
        max_concurrency=max_concurrency,
        max_n=max_n,
        stop_at_score=stop_at_score,
        seed=seed,
        proposal_config=proposal_config,
        search_config=search_config,
        reflective_dataset_enricher=enricher_hook if callable(enricher_hook) else None,
        out_dir=out_dir,
    )
