# summary: "Custody-verified GEPA checkpointing, pickle-free warm-start, reflection callable, and enrichers."
# read_when:
#   - "Changing GEPA run_dir checkpoint receipts, warm-start loading, DSPx reflection wrapping, or enrichers."

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dspx.services.optimize_gepa_state import (
    GEPA_SERIALIZATION_MODE,
    GEPA_STATE_FILENAME,
    apply_gepa_state,
    load_gepa_state,
    sha256_file,
)
from dspx.services.program_snapshot_safety import write_private_bytes_exclusive

DSPX_CHECKPOINT_RECEIPT_FILENAME = "dspx_checkpoint_receipt.json"
DSPX_CHECKPOINT_RECEIPT_SCHEMA = "dspx-gepa-checkpoint-receipt-v1"
DSPX_GEPA_STATE_BIN = "gepa_state.bin"
PINNED_GEPA_GIT_REV = "a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47"
PINNED_GEPA_GIT_URL = f"git+https://github.com/gepa-ai/gepa.git@{PINNED_GEPA_GIT_REV}"
_MAX_RECEIPT_BYTES = 1024 * 1024

__all__ = [
    "DSPX_CHECKPOINT_RECEIPT_FILENAME",
    "DSPX_CHECKPOINT_RECEIPT_SCHEMA",
    "DSPX_GEPA_STATE_BIN",
    "DSPxReflectionCallable",
    "PINNED_GEPA_GIT_REV",
    "PINNED_GEPA_GIT_URL",
    "ScoreSummaryEnricher",
    "finalize_gepa_checkpoint_receipt",
    "installed_gepa_git_rev",
    "prepare_gepa_run_dir",
    "require_gepa_main_capability",
    "validate_checkpoint_run_dir",
    "verify_gepa_checkpoint_receipt",
    "warm_start_student_from_state",
]


def installed_gepa_git_rev() -> str | None:
    """Return the installed GEPA git commit id from direct_url.json if present."""

    try:
        from importlib.metadata import PackageNotFoundError, distribution

        try:
            dist = distribution("gepa")
        except PackageNotFoundError:
            return None
        raw = dist.read_text("direct_url.json")
        if not raw:
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return None
        vcs = parsed.get("vcs_info")
        if isinstance(vcs, dict):
            commit = vcs.get("commit_id")
            if isinstance(commit, str) and commit.strip():
                return commit.strip()
        return None
    except Exception:
        return None


def _missing_gepa_main_error(feature: str, detail: str) -> RuntimeError:
    installed_rev = installed_gepa_git_rev() or "PyPI/unpinned"
    return RuntimeError(
        f"GEPA capability {feature!r} requires pinned gepa-ai/gepa@{PINNED_GEPA_GIT_REV} "
        f"({detail}; installed gepa git rev: {installed_rev}). "
        "The standalone dspx-core wheel declares PEP 508 'gepa>=0.1.4,<0.2.0' for PyPI "
        "portability; install from the locked DSPx workspace or install "
        f"'gepa @ {PINNED_GEPA_GIT_URL}' to enable GEPA main-only capabilities."
    )


def require_gepa_main_capability(feature: str) -> None:
    """Fail closed with actionable guidance if installed gepa lacks a main-only capability."""

    if feature == "combee":
        try:
            mod = importlib.import_module("gepa.proposer.reflective_mutation.combee")
        except ImportError as exc:
            raise _missing_gepa_main_error(feature, str(exc)) from exc
        if not hasattr(mod, "ComBEEReflectionLM"):
            raise _missing_gepa_main_error(feature, "missing ComBEEReflectionLM")
        return
    if feature == "stateless_reflection_lm":
        try:
            mod = importlib.import_module(
                "gepa.proposer.reflective_mutation.reflection_lm"
            )
        except ImportError as exc:
            raise _missing_gepa_main_error(feature, str(exc)) from exc
        if not hasattr(mod, "StatelessReflectionLM"):
            raise _missing_gepa_main_error(feature, "missing StatelessReflectionLM")
        return
    if feature in {"reflective_dataset_enricher", "write_agent_state"}:
        import gepa

        params = inspect.signature(gepa.optimize).parameters
        if feature not in params:
            raise _missing_gepa_main_error(
                feature, f"gepa.optimize lacks {feature!r} parameter"
            )
        return
    if feature == "optimize_anything":
        try:
            oa_mod = importlib.import_module("gepa.optimize_anything")
            launcher_mod = importlib.import_module("gepa.gepa_launcher")
        except ImportError as exc:
            raise _missing_gepa_main_error(feature, str(exc)) from exc
        if not hasattr(oa_mod, "OptimizeAnythingConfig") or not hasattr(
            oa_mod, "optimize_anything"
        ):
            raise _missing_gepa_main_error(
                feature, "missing optimize_anything entrypoints"
            )
        engine_cfg = getattr(launcher_mod, "EngineConfig", None)
        refl_cfg = getattr(launcher_mod, "ReflectionConfig", None)
        if engine_cfg is None or refl_cfg is None:
            raise _missing_gepa_main_error(
                feature, "missing gepa_launcher EngineConfig/ReflectionConfig"
            )
        if "write_agent_state" not in inspect.signature(engine_cfg).parameters:
            raise _missing_gepa_main_error(
                feature, "EngineConfig lacks 'write_agent_state'"
            )
        if "reflective_dataset_enricher" not in inspect.signature(refl_cfg).parameters:
            raise _missing_gepa_main_error(
                feature, "ReflectionConfig lacks 'reflective_dataset_enricher'"
            )
        return
    if feature == "stoppers":
        raise _missing_gepa_main_error(feature, "missing requested GEPA stopper class")
    raise ValueError(f"unknown GEPA capability check: {feature!r}")


def _extract_lm_text(raw_outputs: Any) -> str:
    if isinstance(raw_outputs, str):
        return raw_outputs
    if isinstance(raw_outputs, list) and raw_outputs:
        first = raw_outputs[0]
        if isinstance(first, str):
            return first
        if isinstance(first, Mapping):
            text = first.get("text")
            if isinstance(text, str):
                return text
            raise KeyError("Missing 'text' field in the output from the reflection LM")
        raise TypeError("Unexpected output element type from the reflection LM")
    if isinstance(raw_outputs, Mapping):
        text = raw_outputs.get("text")
        if isinstance(text, str):
            return text
    raise TypeError("Unexpected output type from the reflection LM")


class DSPxReflectionCallable:
    """Adapt a DSPx typed/terminal LM to GEPA's ``prompt -> str`` LanguageModel contract."""

    def __init__(self, delegate: Any) -> None:
        self._delegate = delegate

    def __call__(self, prompt: str | list[dict[str, Any]]) -> str:
        raw = self._delegate(prompt)
        return _extract_lm_text(raw)


class ScoreSummaryEnricher:
    """Deterministic DSPx ReflectiveDatasetEnricher adding aggregate batch statistics."""

    def __call__(
        self,
        *,
        candidate: dict[str, str],
        eval_batch: Any,
        components_to_update: list[str],
        reflective_dataset: Mapping[str, Sequence[Mapping[str, Any]]],
    ) -> dict[str, list[dict[str, Any]]]:
        del candidate, components_to_update
        scores = [float(score) for score in (getattr(eval_batch, "scores", None) or ())]
        batch_size = len(scores)
        mean_score = sum(scores) / batch_size if batch_size else 0.0
        min_score = min(scores) if batch_size else 0.0
        max_score = max(scores) if batch_size else 0.0
        sorted_desc = sorted(scores, reverse=True)

        enriched: dict[str, list[dict[str, Any]]] = {}
        for component, records in reflective_dataset.items():
            updated_records: list[dict[str, Any]] = []
            for idx, record in enumerate(records):
                copied = dict(record)
                example_score = scores[idx] if idx < batch_size else None
                rank = (
                    sorted_desc.index(example_score) + 1
                    if example_score is not None
                    else None
                )
                copied["dspx_batch_stats"] = {
                    "batch_size": batch_size,
                    "batch_mean_score": round(mean_score, 6),
                    "batch_min_score": round(min_score, 6),
                    "batch_max_score": round(max_score, 6),
                    "example_score": (
                        round(example_score, 6) if example_score is not None else None
                    ),
                    "example_rank": rank,
                }
                updated_records.append(copied)
            enriched[str(component)] = updated_records
        return enriched


def _assert_no_symlinks_on_or_under(path: Path, *, label: str) -> None:
    candidate = path.expanduser()
    for ancestor in (candidate, *candidate.parents):
        if ancestor.is_symlink():
            raise ValueError(f"{label} contains a symlink: {ancestor}")
    if candidate.exists():
        if candidate.is_symlink():
            raise ValueError(f"{label} contains a symlink: {candidate}")
        if candidate.is_dir():
            for child in candidate.rglob("*"):
                if child.is_symlink():
                    raise ValueError(f"{label} contains a symlink: {child}")


def _paths_overlap(first: Path, second: Path) -> bool:
    first_resolved = first.expanduser().resolve()
    second_resolved = second.expanduser().resolve()
    return (
        first_resolved == second_resolved
        or first_resolved in second_resolved.parents
        or second_resolved in first_resolved.parents
    )


def validate_checkpoint_run_dir(
    run_dir: Path,
    *,
    out_dir: Path,
    program_path: Path | None = None,
) -> Path:
    """Validate path hygiene and strict segregation of a GEPA checkpoint run_dir."""

    raw = Path(run_dir)
    if not str(raw).strip():
        raise ValueError("checkpoint run_dir must be a non-empty path")
    _assert_no_symlinks_on_or_under(raw, label="GEPA checkpoint run_dir")
    resolved = raw.expanduser().resolve()
    if resolved.exists() and not resolved.is_dir():
        raise ValueError(f"GEPA checkpoint run_dir must be a directory: {resolved}")
    if _paths_overlap(resolved, out_dir):
        raise ValueError(
            "GEPA checkpoint run_dir must not overlap out_dir so out_dir remains pickle-free"
        )
    if program_path is not None and _paths_overlap(resolved, program_path):
        raise ValueError("GEPA checkpoint run_dir must not overlap program_path")
    return resolved


def _max_supported_gepa_schema_version() -> int:
    from gepa.core.state import GEPAState

    return int(getattr(GEPAState, "_VALIDATION_SCHEMA_VERSION", 7))


def verify_gepa_checkpoint_receipt(
    run_dir: Path,
    *,
    expected_program_sha256: str | None = None,
    expected_train_sha256: str | None = None,
    expected_gepa_version: str | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of a DSPx-owned GEPA checkpoint receipt before resume."""

    _assert_no_symlinks_on_or_under(run_dir, label="GEPA checkpoint run_dir")
    resolved = run_dir.expanduser().resolve()
    state_bin = resolved / DSPX_GEPA_STATE_BIN
    receipt_path = resolved / DSPX_CHECKPOINT_RECEIPT_FILENAME

    if state_bin.is_symlink() or not state_bin.is_file():
        raise ValueError(f"GEPA checkpoint state file missing: {state_bin}")
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise ValueError(
            "Refusing to load unverified gepa_state.bin without DSPx checkpoint receipt"
        )
    if receipt_path.stat().st_size > _MAX_RECEIPT_BYTES:
        raise ValueError("GEPA checkpoint receipt exceeds size limit")

    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("GEPA checkpoint receipt is not valid JSON") from exc
    if not isinstance(receipt, dict):
        raise ValueError("GEPA checkpoint receipt must be a JSON object")
    if receipt.get("schema_version") != DSPX_CHECKPOINT_RECEIPT_SCHEMA:
        raise ValueError("GEPA checkpoint receipt schema_version mismatch")
    if receipt.get("checkpoint_pickle_trusted_local_only") is not True:
        raise ValueError("GEPA checkpoint receipt missing trusted-local custody marker")

    recorded_schema = receipt.get("gepa_validation_schema_version")
    max_schema = _max_supported_gepa_schema_version()
    if (
        type(recorded_schema) is not int
        or recorded_schema < 1
        or recorded_schema > max_schema
    ):
        raise ValueError(
            f"GEPA checkpoint validation schema {recorded_schema!r} is unsupported "
            f"(max supported: {max_schema})"
        )

    actual_bin_sha = sha256_file(state_bin)
    if receipt.get("gepa_state_bin_sha256") != actual_bin_sha:
        raise ValueError(
            "GEPA checkpoint gepa_state.bin SHA-256 does not match DSPx receipt"
        )
    if (
        expected_program_sha256 is not None
        and receipt.get("program_sha256") != expected_program_sha256
    ):
        raise ValueError(
            "GEPA checkpoint receipt program_sha256 does not match current program"
        )
    if (
        expected_train_sha256 is not None
        and receipt.get("train_sha256") != expected_train_sha256
    ):
        raise ValueError(
            "GEPA checkpoint receipt train_sha256 does not match current train dataset"
        )
    if (
        expected_gepa_version is not None
        and receipt.get("gepa_version") != expected_gepa_version
    ):
        raise ValueError(
            "GEPA checkpoint receipt gepa_version does not match installed gepa"
        )
    return receipt


def prepare_gepa_run_dir(
    *,
    run_dir: Path,
    out_dir: Path,
    program_path: Path | None,
    train_path: Path | None,
    resume: bool,
    gepa_version: str | None,
) -> dict[str, Any]:
    """Prepare or fail-closed verify a GEPA run_dir before invoking GEPA."""

    resolved = validate_checkpoint_run_dir(
        run_dir, out_dir=out_dir, program_path=program_path
    )
    program_sha = (
        sha256_file(program_path.resolve()) if program_path is not None else None
    )
    train_sha = sha256_file(train_path.resolve()) if train_path is not None else None
    state_bin = resolved / DSPX_GEPA_STATE_BIN
    prior_receipt: dict[str, Any] | None = None

    if resume:
        prior_receipt = verify_gepa_checkpoint_receipt(
            resolved,
            expected_program_sha256=program_sha,
            expected_train_sha256=train_sha,
            expected_gepa_version=gepa_version,
        )
    else:
        if state_bin.exists() or state_bin.is_symlink():
            raise ValueError(
                "Refusing to implicitly load existing gepa_state.bin in run_dir; "
                "use a fresh run_dir or pass resume=True for a DSPx-verified checkpoint"
            )
        resolved.mkdir(parents=True, exist_ok=True)
        os.chmod(resolved, 0o700)

    return {
        "run_dir": resolved,
        "program_sha256": program_sha,
        "train_sha256": train_sha,
        "resumed": resume,
        "prior_receipt_sha256": (
            hashlib.sha256(
                json.dumps(prior_receipt, sort_keys=True, separators=(",", ":")).encode(
                    "utf-8"
                )
            ).hexdigest()
            if prior_receipt is not None
            else None
        ),
    }


def finalize_gepa_checkpoint_receipt(
    *,
    run_dir: Path,
    program_sha256: str | None,
    train_sha256: str | None,
    gepa_version: str | None,
    gepa_git_rev: str | None,
    write_agent_state: bool,
    resumed: bool,
    prior_receipt_sha256: str | None = None,
) -> dict[str, Any]:
    """Write a private DSPx custody receipt binding run_dir's gepa_state.bin."""

    _assert_no_symlinks_on_or_under(run_dir, label="GEPA checkpoint run_dir")
    resolved = run_dir.expanduser().resolve()
    state_bin = resolved / DSPX_GEPA_STATE_BIN
    receipt_path = resolved / DSPX_CHECKPOINT_RECEIPT_FILENAME

    state_bin_exists = state_bin.is_file()
    state_bin_sha = sha256_file(state_bin) if state_bin_exists else None
    iterations_dir = resolved / "iterations"
    agent_iterations = (
        sorted(p.name for p in iterations_dir.iterdir() if p.is_dir())
        if write_agent_state and iterations_dir.is_dir()
        else []
    )
    receipt: dict[str, Any] = {
        "schema_version": DSPX_CHECKPOINT_RECEIPT_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(resolved),
        "gepa_state_bin": DSPX_GEPA_STATE_BIN if state_bin_exists else None,
        "gepa_state_bin_sha256": state_bin_sha,
        "gepa_validation_schema_version": _max_supported_gepa_schema_version(),
        "gepa_version": gepa_version,
        "gepa_git_rev": gepa_git_rev,
        "program_sha256": program_sha256,
        "train_sha256": train_sha256,
        "write_agent_state": bool(write_agent_state),
        "agent_state_iterations": agent_iterations,
        "resumed": bool(resumed),
        "prior_receipt_sha256": prior_receipt_sha256,
        "checkpoint_pickle_trusted_local_only": True,
        "canonical_program_serialization": GEPA_SERIALIZATION_MODE,
    }
    payload = (
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if receipt_path.is_symlink() or (
        receipt_path.exists() and not receipt_path.is_file()
    ):
        raise ValueError(f"Refusing to overwrite non-file receipt: {receipt_path}")
    tmp_path = receipt_path.with_name(
        f".{DSPX_CHECKPOINT_RECEIPT_FILENAME}.{os.getpid()}.tmp"
    )
    if tmp_path.exists() or tmp_path.is_symlink():
        tmp_path.unlink()
    try:
        write_private_bytes_exclusive(tmp_path, payload)
        os.replace(tmp_path, receipt_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return receipt


def warm_start_student_from_state(student: Any, state_dir: Path) -> dict[str, Any]:
    """Warm-start a fresh student module from a verified pickle-free gepa_state.json."""

    resolved = Path(state_dir).expanduser().resolve()
    state = load_gepa_state(resolved, verify_manifest=True)
    apply_gepa_state(student, state)
    state_path = resolved / GEPA_STATE_FILENAME
    return {
        "schema_version": "dspx-gepa-warm-start-v1",
        "source_dir": str(resolved),
        "state_file": GEPA_STATE_FILENAME,
        "state_sha256": sha256_file(state_path),
        "predictor_count": len(state["predictors"]),
        "serialization": GEPA_SERIALIZATION_MODE,
    }
