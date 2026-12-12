# summary: "Optimizes trusted DSPy programs with GEPA and writes reproducibility-bound output manifests."
# read_when:
#   - "Changing GEPA program loading, datasets, metrics, provider setup, or optimizer artifacts."

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, cast

from dspx.services.gepa_checkpoint_custody import (
    finalize_gepa_checkpoint_receipt,
    installed_gepa_git_rev,
    prepare_gepa_run_dir,
    warm_start_student_from_state,
)
from dspx.services.gepa_proposal_policy import (
    GEPAProposalConfig,
    GEPAReceiptCallback,
    TerminalGEPAReflectionLM,
    compile_with_terminal_reflection_effects,
    detach_gepa_run_stats,
    validate_gepa_budget,
    validate_num_threads,
)
from dspx.services.gepa_search_policy import GEPASearchConfig
from dspx.services.optimize_gepa_evaluation import (
    _default_gepa_metric,
    _load_records,
    _make_examples,
    suppress_leaked_tqdm_monitor,
)
from dspx.services.optimize_gepa_manifest import (
    distribution_version as _distribution_version,
    dspx_version as _dspx_version,
    write_gepa_manifest,
)
from dspx.services.optimize_gepa_program import (
    _build_student,
    _import_program_module,
    _normalize_output_from_program,
    _reflective_dataset_enricher_from_program,
    _require_trusted_program_path,
    _resolve_program_io,
)
from dspx.services.optimize_gepa_state import (
    load_gepa_program,
    load_gepa_state,
    save_gepa_state,
)

__all__ = [
    "GEPAResult",
    "GEPASearchConfig",
    "load_gepa_program",
    "load_gepa_state",
    "run_gepa_optimize",
]


@dataclass
class GEPAResult:
    out_dir: Path
    input_keys: List[str]
    output_keys: List[str]
    chosen_output_keys: List[str]
    metric: str
    output_weights: Dict[str, float]
    student_provider: str
    reflection_provider: str
    proposal_config: dict[str, object] | None = None
    run_stats: dict[str, object] | None = None
    search_config: dict[str, object] | None = None
    checkpoint_receipt: dict[str, object] | None = None


def _resolve_optimizer_provider(name: str | None):
    """Resolve one explicit configured provider without running the optimizer."""

    from dspx.provider_registry import create_configured, create_from_env

    return create_configured(name) if name is not None else create_from_env()


def _close_optimizer_provider(lm: object) -> None:
    from dspx.dspy_typed_lm import DSPyTypedLMAdapter
    from dspx.openai_compatible_provider import OpenAICompatibleProvider

    if type(lm) is DSPyTypedLMAdapter and type(lm.provider) is OpenAICompatibleProvider:
        lm.provider.close()


def _build_gepa_constructor_kwargs(
    *,
    auto: Optional[Literal["light", "medium", "heavy"]],
    max_full_evals: Optional[int],
    max_metric_calls: Optional[int],
    reflection_lm: object,
    seed: int,
    num_threads: int,
    proposal_config: GEPAProposalConfig,
    receipt_callback: GEPAReceiptCallback,
    search_config: GEPASearchConfig | None = None,
    program_enricher: Any | None = None,
    reflective_dataset_enricher: Any | None = None,
    resolved_run_dir: Path | None = None,
    val_evaluation_policy: Any | None = None,
) -> dict[str, Any]:
    effective_search = search_config or GEPASearchConfig()
    terminal_reflection = TerminalGEPAReflectionLM(reflection_lm)
    direct_search, nested_search = effective_search.build_dspy_gepa_options(
        terminal_reflection_lm=terminal_reflection,
        seed=seed,
        receipt_callback=receipt_callback,
        program_enricher=program_enricher,
        custom_enricher=reflective_dataset_enricher,
        resolved_run_dir=resolved_run_dir,
        custom_val_evaluation_policy=val_evaluation_policy,
    )
    callbacks: list[Any] = [receipt_callback]
    if resolved_run_dir is not None and effective_search.checkpoint.write_agent_state:
        from gepa.core.callbacks import ReflectiveDatasetDumpCallback

        callbacks.append(ReflectiveDatasetDumpCallback(str(resolved_run_dir)))
    advanced_kwargs = {
        **proposal_config.to_gepa_kwargs(),
        **nested_search,
        "callbacks": callbacks,
    }
    return {
        "auto": auto,
        "max_full_evals": max_full_evals,
        "max_metric_calls": max_metric_calls,
        "reflection_lm": cast(Any, terminal_reflection),
        "seed": seed,
        "num_threads": num_threads,
        "track_stats": True,
        "track_best_outputs": False,
        **direct_search,
        "gepa_kwargs": advanced_kwargs,
    }


def _run_gepa_optimize_in_process(
    *,
    program_path: Path,
    train_path: Path,
    out_dir: Path,
    input_keys: Optional[List[str]] = None,
    output_keys: Optional[List[str]] = None,
    val_path: Optional[Path] = None,
    student_provider: Optional[str] = None,
    reflection_provider: Optional[str] = None,
    auto: Optional[Literal["light", "medium", "heavy"]] = "light",
    max_metric_calls: Optional[int] = None,
    max_full_evals: Optional[int] = None,
    metric: str = "exact",
    output_weights: Optional[Dict[str, float]] = None,
    seed: int = 0,
    nrows: Optional[int] = None,
    num_threads: int = 1,
    proposal_config: GEPAProposalConfig | None = None,
    search_config: GEPASearchConfig | None = None,
    reflective_dataset_enricher: Any | None = None,
    val_evaluation_policy: Any | None = None,
) -> GEPAResult:
    """Run GEPA in-process while deterministically closing owned HTTP providers."""

    import dspy

    validate_num_threads(num_threads)
    effective_proposal = proposal_config or GEPAProposalConfig()
    effective_search = search_config or GEPASearchConfig()
    validate_gepa_budget(
        effective_proposal,
        auto=auto,
        max_metric_calls=max_metric_calls,
        max_full_evals=max_full_evals,
    )

    owned_lms: list[Any] = []
    previous_lm = getattr(dspy.settings, "lm", None)
    try:
        with suppress_leaked_tqdm_monitor():
            return _run_gepa_optimize_impl(
                program_path=program_path,
                train_path=train_path,
                out_dir=out_dir,
                input_keys=input_keys,
                output_keys=output_keys,
                val_path=val_path,
                student_provider=student_provider,
                reflection_provider=reflection_provider,
                auto=auto,
                max_metric_calls=max_metric_calls,
                max_full_evals=max_full_evals,
                metric=metric,
                output_weights=output_weights,
                seed=seed,
                nrows=nrows,
                num_threads=num_threads,
                proposal_config=effective_proposal,
                search_config=effective_search,
                reflective_dataset_enricher=reflective_dataset_enricher,
                val_evaluation_policy=val_evaluation_policy,
                _owned_lms=owned_lms,
            )
    finally:
        try:
            dspy.configure(lm=previous_lm)
        finally:
            for lm in reversed(owned_lms):
                _close_optimizer_provider(lm)


def run_gepa_optimize(
    *,
    program_path: Path,
    train_path: Path,
    out_dir: Path,
    input_keys: Optional[List[str]] = None,
    output_keys: Optional[List[str]] = None,
    val_path: Optional[Path] = None,
    student_provider: Optional[str] = None,
    reflection_provider: Optional[str] = None,
    auto: Optional[Literal["light", "medium", "heavy"]] = "light",
    max_metric_calls: Optional[int] = None,
    max_full_evals: Optional[int] = None,
    metric: str = "exact",
    output_weights: Optional[Dict[str, float]] = None,
    seed: int = 0,
    nrows: Optional[int] = None,
    num_threads: int = 1,
    proposal_config: GEPAProposalConfig | None = None,
    search_config: GEPASearchConfig | None = None,
    reflective_dataset_enricher: Any | None = None,
    val_evaluation_policy: Any | None = None,
) -> GEPAResult:
    """Run GEPA in an isolated child process (or in-process for live Python hooks)."""

    from dspx.services.optimize_gepa_child import (
        build_gepa_child_request,
        run_gepa_optimize_child,
    )
    from dspx.services.optimize_gepa_child_codec import (
        gepa_result_kwargs_from_child_payload,
    )

    validate_num_threads(num_threads)
    effective_proposal = proposal_config or GEPAProposalConfig()
    effective_search = search_config or GEPASearchConfig()
    validate_gepa_budget(
        effective_proposal,
        auto=auto,
        max_metric_calls=max_metric_calls,
        max_full_evals=max_full_evals,
    )
    _require_trusted_program_path(Path(program_path))

    common_kwargs: dict[str, Any] = {
        "program_path": Path(program_path),
        "train_path": Path(train_path),
        "out_dir": Path(out_dir),
        "input_keys": input_keys,
        "output_keys": output_keys,
        "val_path": Path(val_path) if val_path is not None else None,
        "student_provider": student_provider,
        "reflection_provider": reflection_provider,
        "auto": auto,
        "max_metric_calls": max_metric_calls,
        "max_full_evals": max_full_evals,
        "metric": metric,
        "output_weights": output_weights,
        "seed": seed,
        "nrows": nrows,
        "num_threads": num_threads,
        "proposal_config": effective_proposal,
        "search_config": effective_search,
    }
    if reflective_dataset_enricher is not None or val_evaluation_policy is not None:
        return _run_gepa_optimize_in_process(
            **common_kwargs,
            reflective_dataset_enricher=reflective_dataset_enricher,
            val_evaluation_policy=val_evaluation_policy,
        )

    payload = build_gepa_child_request(**common_kwargs)
    return GEPAResult(
        **gepa_result_kwargs_from_child_payload(run_gepa_optimize_child(payload))
    )


def _run_gepa_optimize_impl(
    *,
    program_path: Path,
    train_path: Path,
    out_dir: Path,
    input_keys: Optional[List[str]] = None,
    output_keys: Optional[List[str]] = None,
    val_path: Optional[Path] = None,
    student_provider: Optional[str] = None,
    reflection_provider: Optional[str] = None,
    auto: Optional[Literal["light", "medium", "heavy"]] = "light",
    max_metric_calls: Optional[int] = None,
    max_full_evals: Optional[int] = None,
    metric: str = "exact",
    output_weights: Optional[Dict[str, float]] = None,
    seed: int = 0,
    nrows: Optional[int] = None,
    num_threads: int = 1,
    proposal_config: GEPAProposalConfig,
    search_config: GEPASearchConfig,
    reflective_dataset_enricher: Any | None,
    val_evaluation_policy: Any | None,
    _owned_lms: list[Any],
) -> GEPAResult:
    """Optimize a trusted DSPy program via GEPA and persist pickle-free state + manifest."""

    import os

    import dspy
    from dspy.teleprompt.gepa.gepa import GEPA
    from dspx.provider_runtime import provider_metadata_from_instance

    gepa_version = _distribution_version("gepa")
    gepa_git_rev = installed_gepa_git_rev()
    checkpoint_ctx: dict[str, Any] | None = None
    if search_config.checkpoint.run_dir is not None:
        checkpoint_ctx = prepare_gepa_run_dir(
            run_dir=Path(search_config.checkpoint.run_dir),
            out_dir=Path(out_dir),
            program_path=Path(program_path),
            train_path=Path(train_path),
            resume=search_config.checkpoint.resume,
            gepa_version=gepa_version,
        )

    student_lm = _resolve_optimizer_provider(student_provider)
    _owned_lms.append(student_lm)
    reflection_lm = _resolve_optimizer_provider(
        reflection_provider if reflection_provider is not None else student_provider
    )
    if reflection_lm is not student_lm:
        _owned_lms.append(reflection_lm)

    dspy.configure(lm=student_lm)
    mod = _import_program_module(Path(program_path))
    student = _build_student(mod)

    warm_start_info: dict[str, Any] | None = None
    if search_config.checkpoint.resume_from_state is not None:
        warm_start_info = warm_start_student_from_state(
            student, Path(search_config.checkpoint.resume_from_state)
        )

    in_keys, out_keys, weights = _resolve_program_io(
        mod,
        student,
        input_keys=input_keys,
        output_keys=output_keys,
        output_weights=output_weights,
    )
    train_records = _load_records(Path(train_path), nrows=nrows)
    trainset = _make_examples(train_records, input_keys=in_keys, output_keys=out_keys)
    val_records: list[dict[str, Any]] = []
    valset = None
    if val_path is not None:
        val_records = _load_records(Path(val_path), nrows=nrows)
        valset = _make_examples(val_records, input_keys=in_keys, output_keys=out_keys)

    receipt_callback = GEPAReceiptCallback()
    gepa_constructor_kwargs = _build_gepa_constructor_kwargs(
        auto=auto,
        max_full_evals=max_full_evals,
        max_metric_calls=max_metric_calls,
        reflection_lm=reflection_lm,
        seed=seed,
        num_threads=num_threads,
        proposal_config=proposal_config,
        receipt_callback=receipt_callback,
        search_config=search_config,
        program_enricher=_reflective_dataset_enricher_from_program(mod),
        reflective_dataset_enricher=reflective_dataset_enricher,
        resolved_run_dir=(
            cast(Path, checkpoint_ctx["run_dir"])
            if checkpoint_ctx is not None
            else None
        ),
        val_evaluation_policy=val_evaluation_policy,
    )

    gepa: Any = GEPA(
        _default_gepa_metric(
            out_keys,
            metric_name=metric,
            output_weights=weights,
            normalize_output=_normalize_output_from_program(mod),
        ),
        **gepa_constructor_kwargs,
    )
    compiled: Any = compile_with_terminal_reflection_effects(
        gepa,
        student=cast(Any, student),
        trainset=cast(Any, trainset),
        valset=cast(Any, valset),
    )
    run_stats = detach_gepa_run_stats(
        compiled, event_counts=receipt_callback.to_manifest()
    )

    checkpoint_receipt: dict[str, Any] | None = None
    if checkpoint_ctx is not None:
        checkpoint_receipt = finalize_gepa_checkpoint_receipt(
            run_dir=cast(Path, checkpoint_ctx["run_dir"]),
            program_sha256=checkpoint_ctx["program_sha256"],
            train_sha256=checkpoint_ctx["train_sha256"],
            gepa_version=gepa_version,
            gepa_git_rev=gepa_git_rev,
            write_agent_state=search_config.checkpoint.write_agent_state,
            resumed=bool(checkpoint_ctx["resumed"]),
            prior_receipt_sha256=checkpoint_ctx["prior_receipt_sha256"],
        )

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dspy_version = str(getattr(dspy, "__version__", "unknown"))
    dspx_ver = _dspx_version()
    state_artifact = save_gepa_state(
        compiled,
        out_dir=out_dir,
        input_keys=in_keys,
        output_keys=out_keys,
        dspy_version=dspy_version,
        gepa_version=gepa_version,
        dspx_version=dspx_ver,
    )

    student_provider_name = student_provider or os.getenv("DSPX_PROVIDER", "stub")
    reflection_provider_name = (
        reflection_provider or student_provider or os.getenv("DSPX_PROVIDER", "stub")
    )
    student_metadata = provider_metadata_from_instance(
        str(student_provider_name), student_lm
    )
    reflection_metadata = provider_metadata_from_instance(
        str(reflection_provider_name), reflection_lm
    )
    proposal_manifest = proposal_config.to_manifest()
    search_manifest = search_config.to_manifest()
    write_gepa_manifest(
        out_dir=out_dir,
        program_path=program_path,
        train_path=train_path,
        val_path=val_path,
        nrows=nrows,
        train_count=len(train_records),
        val_count=len(val_records),
        in_keys=in_keys,
        out_keys=out_keys,
        metric=metric,
        weights=weights,
        auto=auto,
        max_metric_calls=max_metric_calls,
        max_full_evals=max_full_evals,
        seed=seed,
        dspy_version=dspy_version,
        gepa_version=gepa_version,
        gepa_git_rev=gepa_git_rev,
        dspx_ver=dspx_ver,
        proposal_manifest=proposal_manifest,
        search_manifest=search_manifest,
        run_stats=run_stats,
        state_artifact=state_artifact,
        student_metadata=student_metadata,
        reflection_metadata=reflection_metadata,
        checkpoint_receipt=checkpoint_receipt,
        warm_start_info=warm_start_info,
    )

    return GEPAResult(
        out_dir=out_dir,
        input_keys=in_keys,
        output_keys=out_keys,
        chosen_output_keys=out_keys,
        metric=metric,
        output_weights=weights,
        student_provider=str(student_metadata["provider"]),
        reflection_provider=str(reflection_metadata["provider"]),
        proposal_config=proposal_manifest,
        run_stats=run_stats,
        search_config=search_manifest,
        checkpoint_receipt=checkpoint_receipt,
    )
