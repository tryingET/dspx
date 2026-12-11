# summary: "Defines the CLI commands for bounded GEPA optimization and optimize_anything."
# read_when:
#   - "Changing optimizer provider resolution, budget selection, search policy flags, or dataset options."

"""Program optimization commands.

Commands for running DSPy optimizers like GEPA and GEPA optimize_anything.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Literal, Optional, cast

import typer

from dspx.cli.commands.optimize_anything import register_optimize_anything_command
from dspx.cli.utils import ensure_env

app = typer.Typer(no_args_is_help=True)
register_optimize_anything_command(app)


def _resolve_optimize_providers(
    student_provider: Optional[str], reflection_provider: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    student = (
        student_provider
        if student_provider is not None
        else os.getenv("DSPX_OPTIMIZE_STUDENT_PROVIDER") or os.getenv("DSPX_PROVIDER")
    )
    reflection = (
        reflection_provider
        if reflection_provider is not None
        else os.getenv("DSPX_OPTIMIZE_REFLECTION_PROVIDER") or student
    )
    return student, reflection


def _parse_output_weights(output_weight: List[str]) -> Optional[dict[str, float]]:
    if not output_weight:
        return None
    weights: dict[str, float] = {}
    for item in output_weight:
        if "=" not in item:
            raise typer.BadParameter(
                "Invalid --output-weight; expected key=float",
                param_hint="--output-weight",
            )
        k, v = item.split("=", 1)
        k = k.strip()
        if not k:
            raise typer.BadParameter(
                "Invalid --output-weight; empty key", param_hint="--output-weight"
            )
        try:
            weights[k] = float(v.strip())
        except Exception as exc:
            raise typer.BadParameter(
                "Invalid --output-weight; value must be float",
                param_hint="--output-weight",
            ) from exc
    return weights


@app.command("gepa")
def optimize_gepa(
    program: Path = typer.Option(
        ...,
        "--program",
        help="Path to a Python file exporting build_student() -> dspy.Module",
        exists=True,
        file_okay=True,
        dir_okay=False,
    ),
    train: Path = typer.Option(
        ...,
        "--train",
        help="Training dataset path (.csv/.parquet) with columns matching module inputs + output",
        exists=True,
        file_okay=True,
        dir_okay=False,
    ),
    out: Path = typer.Option(
        ...,
        "--out",
        help="Output directory to save pickle-free optimized GEPA state and manifest",
        file_okay=False,
        dir_okay=True,
    ),
    val: Optional[Path] = typer.Option(
        None,
        "--val",
        help="Optional validation dataset path (.csv/.parquet)",
        exists=True,
        file_okay=True,
        dir_okay=False,
    ),
    input_keys: List[str] = typer.Option(
        [],
        "--input",
        help="Input column/key (repeatable). If omitted, inferred from io_spec() or module signature.",
    ),
    output_keys: List[str] = typer.Option(
        [],
        "--output-key",
        help="Output column/key (repeatable). If omitted, inferred from io_spec() or module signature.",
    ),
    metric: str = typer.Option(
        "exact", help="Metric: exact|contains|f1 (per output, averaged)"
    ),
    output_weight: List[str] = typer.Option(
        [],
        "--output-weight",
        help="Per-output weight as key=float (repeatable). Overrides defaults; can also be provided by program output_weights().",
    ),
    student_provider: Optional[str] = typer.Option(
        None,
        "--student-provider",
        help="Student provider: stub or configured openai-compatible (default: DSPX_PROVIDER).",
    ),
    reflection_provider: Optional[str] = typer.Option(
        None,
        "--reflection-provider",
        help="Reflection provider: stub or configured openai-compatible (default: student).",
    ),
    auto: Optional[str] = typer.Option(
        None,
        help="GEPA intensity: light|medium|heavy (required unless using --max-metric-calls/--max-full-evals).",
    ),
    max_metric_calls: Optional[int] = typer.Option(
        None,
        help="GEPA metric-call stop threshold checked between iterations; not a hard effect ceiling.",
    ),
    max_full_evals: Optional[int] = typer.Option(
        None,
        help="Limit full evaluations (alternative GEPA budget selector).",
    ),
    proposal_sampling: Literal[
        "single", "same-parent", "independent", "pxn"
    ] = typer.Option(
        "single",
        "--proposal-sampling",
        help="GEPA proposal sampling strategy.",
    ),
    proposal_n: int = typer.Option(
        1,
        "--proposal-n",
        help="Mutations per iteration, or mutations per parent for pxn (bounded to 8).",
    ),
    proposal_p: int = typer.Option(
        1,
        "--proposal-p",
        help="Parent count for pxn sampling (bounded to 4; p*n must be <=8).",
    ),
    proposal_selection: Literal[
        "all-improvements", "best-improvement", "top-k-improvements"
    ] = typer.Option(
        "all-improvements",
        "--proposal-selection",
        help="Which improving proposals enter full validation.",
    ),
    proposal_top_k: int = typer.Option(
        1,
        "--proposal-top-k",
        help="Selection count for top-k-improvements; otherwise must remain 1.",
    ),
    proposal_acceptance: Literal[
        "strict-improvement", "improvement-or-equal"
    ] = typer.Option(
        "strict-improvement",
        "--proposal-acceptance",
        help="Minibatch acceptance criterion for generated proposals.",
    ),
    no_merge: bool = typer.Option(
        False,
        "--no-merge",
        help="Disable GEPA Pareto candidate merging.",
    ),
    max_merge_invocations: int = typer.Option(
        5,
        "--max-merge-invocations",
        help="Maximum merge invocations (0..64).",
    ),
    merge_val_overlap_floor: int = typer.Option(
        5,
        "--merge-val-overlap-floor",
        help="Minimum shared validation IDs between merge parents (1..256).",
    ),
    frontier_type: Literal[
        "instance", "objective", "hybrid", "cartesian"
    ] = typer.Option(
        "instance",
        "--frontier-type",
        help="GEPA Pareto frontier mode.",
    ),
    candidate_selection: Literal[
        "pareto", "current_best", "epsilon_greedy", "top_k_pareto"
    ] = typer.Option(
        "pareto",
        "--candidate-selection",
        help="GEPA candidate selection strategy.",
    ),
    cache_evaluation: bool = typer.Option(
        False,
        "--cache-evaluation",
        help="Enable split-namespaced evaluation caching.",
    ),
    no_improvement_patience: Optional[int] = typer.Option(
        None,
        "--no-improvement-patience",
        help="Stop after N iterations without validation improvement.",
    ),
    score_threshold: Optional[float] = typer.Option(
        None,
        "--score-threshold",
        help="Stop once validation score reaches this threshold.",
    ),
    timeout_seconds: Optional[float] = typer.Option(
        None,
        "--timeout-seconds",
        help="Monotonic wall-clock timeout stopper in seconds.",
    ),
    max_tracked_candidates: Optional[int] = typer.Option(
        None,
        "--max-tracked-candidates",
        help="Stop once this many candidates are tracked.",
    ),
    max_candidate_proposals: Optional[int] = typer.Option(
        None,
        "--max-candidate-proposals",
        help="Stop after this many proposal iterations.",
    ),
    reflection_mode: Literal["default", "combee"] = typer.Option(
        "default",
        "--reflection-mode",
        help="Reflection strategy: default or combee (map/reduce scan aggregation).",
    ),
    reflection_minibatch_size: int = typer.Option(
        3,
        "--reflection-minibatch-size",
        help="Number of examples per reflection minibatch (1..128).",
    ),
    no_skip_perfect_score: bool = typer.Option(
        False,
        "--no-skip-perfect-score",
        help="Do not skip reflection on minibatches with perfect score.",
    ),
    component_selector: Literal["round_robin", "all"] = typer.Option(
        "round_robin",
        "--component-selector",
        help="Component selection strategy for reflection.",
    ),
    combee_duplication_factor: int = typer.Option(
        2,
        "--combee-duplication-factor",
        help="ComBEE augmented shuffle duplication factor (1..8, requires combee).",
    ),
    no_combee_batch: bool = typer.Option(
        False,
        "--no-combee-batch",
        help="Disable ComBEE batched wave reflection (requires combee).",
    ),
    dataset_enricher: Literal["none", "score-summary", "program-hook"] = typer.Option(
        "none",
        "--dataset-enricher",
        help="Reflective dataset enricher mode.",
    ),
    run_dir: Optional[Path] = typer.Option(
        None,
        "--run-dir",
        help="Optional segregated checkpoint directory (must not overlap --out).",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        help="Resume a DSPx-receipted checkpoint inside --run-dir.",
    ),
    write_agent_state: bool = typer.Option(
        False,
        "--write-agent-state",
        help="Write structured iterations/<id>/ and pareto/ JSON trees under --run-dir.",
    ),
    resume_from_state: Optional[Path] = typer.Option(
        None,
        "--resume-from-state",
        help="Pickle-free warm-start from a prior DSPx optimizer output directory (gepa_state.json).",
    ),
    num_threads: int = typer.Option(
        1,
        "--num-threads",
        help="DSPy evaluation threads (1..32). Provider effects remain serialized by the typed adapter.",
    ),
    seed: int = typer.Option(0, help="Deterministic seed for GEPA search"),
    nrows: Optional[int] = typer.Option(
        None, help="Optional cap on rows loaded from train/val datasets"
    ),
) -> None:
    """Run GEPA optimization on a trusted DSPy program."""
    from dspx.services.gepa_proposal_policy import (
        GEPAProposalConfig,
        validate_gepa_budget,
        validate_num_threads,
    )
    from dspx.services.gepa_search_policy import (
        GEPACheckpointConfig,
        GEPAFrontierConfig,
        GEPAMergeConfig,
        GEPAReflectionConfig,
        GEPASearchConfig,
        GEPAStopperConfig,
    )
    from dspx.services.optimize_service import run_gepa_optimize

    try:
        proposal_config = GEPAProposalConfig(
            sampling=proposal_sampling,
            proposal_n=proposal_n,
            proposal_p=proposal_p,
            selection=proposal_selection,
            top_k=proposal_top_k,
            acceptance=proposal_acceptance,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--proposal-sampling") from exc
    use_merge = not no_merge
    try:
        search_config = GEPASearchConfig(
            merge=GEPAMergeConfig(
                use_merge=use_merge,
                max_merge_invocations=(max_merge_invocations if use_merge else 0),
                merge_val_overlap_floor=merge_val_overlap_floor,
            ),
            frontier=GEPAFrontierConfig(
                frontier_type=frontier_type,
                candidate_selection_strategy=candidate_selection,
                cache_evaluation=cache_evaluation,
            ),
            stoppers=GEPAStopperConfig(
                no_improvement_patience=no_improvement_patience,
                score_threshold=score_threshold,
                timeout_seconds=timeout_seconds,
                max_tracked_candidates=max_tracked_candidates,
                max_candidate_proposals=max_candidate_proposals,
            ),
            reflection=GEPAReflectionConfig(
                mode=reflection_mode,
                reflection_minibatch_size=reflection_minibatch_size,
                skip_perfect_score=not no_skip_perfect_score,
                component_selector=component_selector,
                combee_duplication_factor=combee_duplication_factor,
                combee_batch_reflection=not no_combee_batch,
                dataset_enricher=dataset_enricher,
            ),
            checkpoint=GEPACheckpointConfig(
                run_dir=str(run_dir) if run_dir is not None else None,
                resume=resume,
                write_agent_state=write_agent_state,
                resume_from_state=(
                    str(resume_from_state) if resume_from_state is not None else None
                ),
            ),
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    try:
        validate_gepa_budget(
            proposal_config,
            auto=auto,
            max_metric_calls=max_metric_calls,
            max_full_evals=max_full_evals,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--max-metric-calls") from exc
    try:
        validate_num_threads(num_threads)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--num-threads") from exc

    ensure_env(student_provider)
    student_provider, reflection_provider = _resolve_optimize_providers(
        student_provider, reflection_provider
    )
    weights = _parse_output_weights(output_weight)

    res = run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out,
        input_keys=input_keys or None,
        output_keys=output_keys or None,
        student_provider=student_provider,
        reflection_provider=reflection_provider,
        auto=cast(Optional[Literal["light", "medium", "heavy"]], auto),
        max_metric_calls=int(max_metric_calls)
        if max_metric_calls is not None
        else None,
        max_full_evals=int(max_full_evals) if max_full_evals is not None else None,
        metric=metric,
        output_weights=weights,
        seed=int(seed),
        nrows=nrows,
        num_threads=num_threads,
        proposal_config=proposal_config,
        search_config=search_config,
    )
    typer.echo(str(res.out_dir))
