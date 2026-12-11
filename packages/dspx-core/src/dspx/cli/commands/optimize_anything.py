# summary: "Defines the CLI subcommand `dspx optimize anything` backed by GEPA optimize_anything."
# read_when:
#   - "Changing `dspx optimize anything` CLI flags, engine selection, or search policy options."

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal, Optional

import typer

from dspx.cli.utils import ensure_env


def register_optimize_anything_command(app: typer.Typer) -> None:
    """Register `dspx optimize anything` onto the optimize Typer app."""

    @app.command("anything")
    def optimize_anything_cmd(
        evaluator_module: Path = typer.Option(
            ...,
            "--evaluator-module",
            help="Path to a trusted Python file exporting evaluate(...) and/or evaluate_batch(...)",
            exists=True,
            file_okay=True,
            dir_okay=False,
        ),
        out: Path = typer.Option(
            ...,
            "--out",
            help="Output directory for pickle-free optimize_anything_state.json and manifest.json",
            file_okay=False,
            dir_okay=True,
        ),
        engine: Literal["gepa", "best_of_n"] = typer.Option(
            "gepa",
            "--engine",
            help="Optimization engine: gepa or best_of_n (both LiteLLM-free via DSPx providers).",
        ),
        seed_candidate: Optional[str] = typer.Option(
            None,
            "--seed-candidate",
            help="Optional initial candidate text (omit to use module seed_candidate() or seedless mode).",
        ),
        objective: Optional[str] = typer.Option(
            None,
            "--objective",
            help="Optimization goal statement (required for seedless mode).",
        ),
        background: Optional[str] = typer.Option(
            None,
            "--background",
            help="Optional domain context and constraints for reflection.",
        ),
        reflection_provider: Optional[str] = typer.Option(
            None,
            "--reflection-provider",
            help="DSPx provider for reflection/sampling (defaults to explicit DSPX_PROVIDER).",
        ),
        max_evals: int = typer.Option(
            20,
            "--max-evals",
            help="Maximum evaluation-server calls (1..100000).",
        ),
        max_concurrency: int = typer.Option(
            1,
            "--max-concurrency",
            help="Evaluation concurrency (1..32).",
        ),
        max_n: Optional[int] = typer.Option(
            None,
            "--max-n",
            help="Optional sample cap for best_of_n engine (1..1024).",
        ),
        stop_at_score: Optional[float] = typer.Option(
            None,
            "--stop-at-score",
            help="Optional early-stop score threshold.",
        ),
        use_merge: bool = typer.Option(
            True,
            "--use-merge/--no-merge",
            help="Enable or disable GEPA Pareto merging.",
        ),
        max_merge_invocations: int = typer.Option(
            5,
            "--max-merge-invocations",
            help="Maximum GEPA merge invocations (0..64).",
        ),
        frontier_type: Literal[
            "instance", "objective", "hybrid", "cartesian"
        ] = typer.Option(
            "instance",
            "--frontier-type",
            help="Pareto frontier tracking mode.",
        ),
        candidate_selection: Literal[
            "pareto", "current_best", "epsilon_greedy", "top_k_pareto"
        ] = typer.Option(
            "pareto",
            "--candidate-selection",
            help="Candidate selection strategy.",
        ),
        cache_evaluation: bool = typer.Option(
            False,
            "--cache-evaluation/--no-cache-evaluation",
            help="Enable split-namespaced evaluation caching.",
        ),
        reflection_mode: Literal["default", "combee"] = typer.Option(
            "default",
            "--reflection-mode",
            help="Reflection strategy: default or combee (map/reduce scan aggregation).",
        ),
        combee_duplication_factor: int = typer.Option(
            2,
            "--combee-duplication-factor",
            help="ComBEE augmented shuffle duplication factor (1..8, requires --reflection-mode combee).",
        ),
        dataset_enricher: Literal[
            "none", "score-summary", "program-hook"
        ] = typer.Option(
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
            "--resume/--no-resume",
            help="Resume a DSPx-receipted checkpoint inside --run-dir.",
        ),
        write_agent_state: bool = typer.Option(
            False,
            "--write-agent-state/--no-write-agent-state",
            help="Write structured iterations/<id>/ and pareto/ JSON trees under --run-dir.",
        ),
        seed: int = typer.Option(0, help="Deterministic search seed."),
    ) -> None:
        """Run GEPA optimize_anything against a trusted local evaluator module."""

        from dspx.services.gepa_search_policy import (
            GEPACheckpointConfig,
            GEPAFrontierConfig,
            GEPAMergeConfig,
            GEPAReflectionConfig,
            GEPASearchConfig,
        )
        from dspx.services.optimize_gepa_anything import (
            run_optimize_anything_from_module,
        )

        try:
            search_config = GEPASearchConfig(
                merge=GEPAMergeConfig(
                    use_merge=use_merge,
                    max_merge_invocations=(max_merge_invocations if use_merge else 0),
                ),
                frontier=GEPAFrontierConfig(
                    frontier_type=frontier_type,
                    candidate_selection_strategy=candidate_selection,
                    cache_evaluation=cache_evaluation,
                ),
                reflection=GEPAReflectionConfig(
                    mode=reflection_mode,
                    combee_duplication_factor=combee_duplication_factor,
                    dataset_enricher=dataset_enricher,
                ),
                checkpoint=GEPACheckpointConfig(
                    run_dir=str(run_dir) if run_dir is not None else None,
                    resume=resume,
                    write_agent_state=write_agent_state,
                ),
            )
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc

        resolved_provider = (
            reflection_provider
            if reflection_provider is not None
            else os.getenv("DSPX_OPTIMIZE_REFLECTION_PROVIDER")
            or os.getenv("DSPX_PROVIDER")
        )
        ensure_env(resolved_provider)
        res = run_optimize_anything_from_module(
            evaluator_module=evaluator_module,
            seed_candidate=seed_candidate,
            objective=objective,
            background=background,
            engine=engine,
            reflection_provider=resolved_provider,
            max_evals=max_evals,
            max_concurrency=max_concurrency,
            max_n=max_n,
            stop_at_score=stop_at_score,
            seed=seed,
            search_config=search_config,
            out_dir=out,
        )
        typer.echo(
            json.dumps(
                {
                    "engine": res.engine,
                    "best_score": res.best_score,
                    "total_evals": res.total_evals,
                    "out_dir": str(res.out_dir) if res.out_dir is not None else None,
                },
                sort_keys=True,
            )
        )
