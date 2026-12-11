# summary: "Optimizes trusted DSPy programs with GEPA and writes reproducibility-bound output manifests."
# read_when:
#   - "Changing GEPA program loading, datasets, metrics, provider setup, or optimizer artifacts."

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, cast

from dspx.services.gepa_proposal_policy import (
    GEPAProposalConfig,
    GEPAReceiptCallback,
    TerminalGEPAReflectionLM,
    compile_with_terminal_reflection_effects,
    detach_gepa_run_stats,
    validate_gepa_budget,
    validate_num_threads,
)
from dspx.services.optimize_gepa_evaluation import (
    _default_gepa_metric,
    _load_records,
    _make_examples,
)
from dspx.services.optimize_gepa_program import (
    _build_student,
    _import_program_module,
    _normalize_output_from_program,
    _require_trusted_program_path,
    _resolve_program_io,
)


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


def _sha256_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _optimizer_output_payload_inventory(root: Path) -> dict[str, Any]:
    import hashlib
    import json

    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "manifest.json":
            continue
        files.append(
            {
                "path": rel,
                "sha256": _sha256_file(path),
                "size_bytes": path.stat().st_size,
            }
        )
    tree_text = json.dumps(
        files, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return {
        "hash_algorithm": "sha256",
        "tree_hash": hashlib.sha256(tree_text.encode("utf-8")).hexdigest(),
        "files": files,
        "excludes": ["manifest.json"],
    }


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
) -> dict[str, Any]:
    advanced_kwargs = proposal_config.to_gepa_kwargs()
    advanced_kwargs["callbacks"] = [receipt_callback]
    return {
        "auto": auto,
        "max_full_evals": max_full_evals,
        "max_metric_calls": max_metric_calls,
        "reflection_lm": cast(Any, TerminalGEPAReflectionLM(reflection_lm)),
        "seed": seed,
        "num_threads": num_threads,
        "track_stats": True,
        "track_best_outputs": False,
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
) -> GEPAResult:
    """Run GEPA in-process while deterministically closing owned HTTP providers."""

    import dspy

    validate_num_threads(num_threads)
    effective_proposal_config = proposal_config or GEPAProposalConfig()
    validate_gepa_budget(
        effective_proposal_config,
        auto=auto,
        max_metric_calls=max_metric_calls,
        max_full_evals=max_full_evals,
    )

    owned_lms: list[Any] = []
    previous_lm = getattr(dspy.settings, "lm", None)
    try:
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
            proposal_config=effective_proposal_config,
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
) -> GEPAResult:
    """Run GEPA in an isolated child process so progress monitors stay process-owned."""

    from dspx.services.optimize_gepa_child import (
        build_gepa_child_request,
        run_gepa_optimize_child,
    )

    validate_num_threads(num_threads)
    effective_proposal_config = proposal_config or GEPAProposalConfig()
    validate_gepa_budget(
        effective_proposal_config,
        auto=auto,
        max_metric_calls=max_metric_calls,
        max_full_evals=max_full_evals,
    )
    _require_trusted_program_path(Path(program_path))

    payload = build_gepa_child_request(
        program_path=Path(program_path),
        train_path=Path(train_path),
        out_dir=Path(out_dir),
        input_keys=input_keys,
        output_keys=output_keys,
        val_path=Path(val_path) if val_path is not None else None,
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
        proposal_config=effective_proposal_config,
    )
    raw = run_gepa_optimize_child(payload)
    return GEPAResult(
        out_dir=Path(str(raw["out_dir"])),
        input_keys=[str(k) for k in raw["input_keys"]],
        output_keys=[str(k) for k in raw["output_keys"]],
        chosen_output_keys=[str(k) for k in raw["chosen_output_keys"]],
        metric=str(raw["metric"]),
        output_weights={str(k): float(v) for k, v in raw["output_weights"].items()},
        student_provider=str(raw["student_provider"]),
        reflection_provider=str(raw["reflection_provider"]),
        proposal_config=(
            dict(raw["proposal_config"])
            if isinstance(raw.get("proposal_config"), dict)
            else None
        ),
        run_stats=(
            dict(raw["run_stats"]) if isinstance(raw.get("run_stats"), dict) else None
        ),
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
    _owned_lms: list[Any],
) -> GEPAResult:
    """
    Optimize a DSPy program/module via GEPA and save it as a loadable program dir.

    Provider selection:
    - student_provider defaults to DSPX_PROVIDER (supported default: stub).
    - reflection_provider defaults to student_provider.

    Program requirements:
    - PROGRAM_PATH must export build_student() -> dspy.Module
    - Provide IO in one of three ways (in order of preference):
      1) Pass input_keys/output_keys explicitly
      2) Export io_spec() -> (inputs, outputs) or {'inputs': [...], 'outputs': [...]}
      3) Student exposes student.predict.signature.{input_fields,output_fields}
    """
    import json
    import os
    from datetime import datetime, timezone

    import dspy
    from dspx.provider_runtime import provider_metadata_from_instance

    student_lm = _resolve_optimizer_provider(student_provider)
    _owned_lms.append(student_lm)
    reflection_lm = _resolve_optimizer_provider(
        reflection_provider if reflection_provider is not None else student_provider
    )
    if reflection_lm is not student_lm:
        _owned_lms.append(reflection_lm)

    # Ensure GEPA + Predict calls use the student LM; GEPA reflections use reflection_lm.
    dspy.configure(lm=student_lm)

    mod = _import_program_module(Path(program_path))
    student = _build_student(mod)

    in_keys, out_keys, weights = _resolve_program_io(
        mod,
        student,
        input_keys=input_keys,
        output_keys=output_keys,
        output_weights=output_weights,
    )

    train_records = _load_records(Path(train_path), nrows=nrows)
    trainset = _make_examples(train_records, input_keys=in_keys, output_keys=out_keys)
    valset = None
    if val_path is not None:
        val_records = _load_records(Path(val_path), nrows=nrows)
        valset = _make_examples(val_records, input_keys=in_keys, output_keys=out_keys)

    from dspy.teleprompt.gepa.gepa import GEPA

    normalize_output = _normalize_output_from_program(mod)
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
    )

    gepa: Any = GEPA(
        _default_gepa_metric(
            out_keys,
            metric_name=metric,
            output_weights=weights,
            normalize_output=normalize_output,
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
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Save the whole program so we can load it later without source imports.
    # DSPy 3.1+ requires: `dspy.load(out_dir, allow_pickle=True)`.
    compiled.save(str(out_dir), save_program=True)

    # Capture source + manifest for auditability and offline repro.
    source_dir = out_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    program_path = Path(program_path).resolve()
    copied_program = source_dir / program_path.name
    copied_program.write_bytes(program_path.read_bytes())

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

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dspy_version": getattr(dspy, "__version__", "unknown"),
        "gepa_version": _distribution_version("gepa"),
        "dspx_version": _dspx_version(),
        "python": _python_env(),
        "program": {
            "path": str(program_path),
            "sha256": _sha256_file(program_path),
            "copied_to": str(copied_program),
        },
        "dataset": {
            "train": {
                "path": str(Path(train_path)),
                "sha256": _sha256_file(Path(train_path)),
                "nrows_cap": nrows,
                "nrows_loaded": len(train_records),
            },
            "val": (
                {
                    "path": str(Path(val_path)),
                    "sha256": _sha256_file(Path(val_path)),
                    "nrows_cap": nrows,
                    "nrows_loaded": len(val_records) if val_path is not None else 0,
                }
                if val_path is not None
                else None
            ),
        },
        "io": {"inputs": in_keys, "outputs": out_keys},
        "gepa": {
            "metric": metric,
            "output_weights": weights,
            "auto": auto,
            "max_metric_calls": max_metric_calls,
            "max_full_evals": max_full_evals,
            "seed": seed,
            "proposal_config": proposal_config.to_manifest(),
            "run_stats": run_stats,
            "metric_budget_semantics": "iteration_boundary_stop_threshold_not_hard_ceiling",
        },
        "providers": {
            "student": student_metadata,
            "reflection": reflection_metadata,
        },
        "output_payload": _optimizer_output_payload_inventory(out_dir),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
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
        proposal_config=proposal_config.to_manifest(),
        run_stats=run_stats,
    )


def _distribution_version(distribution: str) -> str | None:
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version(distribution)
        except PackageNotFoundError:
            return None
    except Exception:
        return None


def _dspx_version() -> str | None:
    return _distribution_version("dspx")


def _python_env() -> dict[str, str]:
    import platform
    import sys

    return {
        "executable": sys.executable,
        "version": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
    }
