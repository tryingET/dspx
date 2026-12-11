# summary: "Builds and writes canonical GEPA optimizer manifests and environment provenance."
# read_when:
#   - "Changing GEPA optimizer manifest shape, source copying, or distribution version metadata."

from __future__ import annotations

from datetime import datetime, timezone
import json
import platform
import sys
from pathlib import Path
from typing import Any

from dspx.services.optimize_gepa_state import (
    GEPA_SERIALIZATION_MODE,
    GEPA_STATE_SCHEMA_VERSION,
    optimizer_output_payload_inventory,
    sha256_file,
)


def distribution_version(distribution: str) -> str | None:
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version(distribution)
        except PackageNotFoundError:
            return None
    except Exception:
        return None


def dspx_version() -> str | None:
    return distribution_version("dspx")


def python_env() -> dict[str, str]:
    return {
        "executable": sys.executable,
        "version": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
    }


def write_gepa_manifest(
    *,
    out_dir: Path,
    program_path: Path,
    train_path: Path,
    val_path: Path | None,
    nrows: int | None,
    train_count: int,
    val_count: int,
    in_keys: list[str],
    out_keys: list[str],
    metric: str,
    weights: dict[str, float],
    auto: str | None,
    max_metric_calls: int | None,
    max_full_evals: int | None,
    seed: int,
    dspy_version: str,
    gepa_version: str | None,
    gepa_git_rev: str | None,
    dspx_ver: str | None,
    proposal_manifest: dict[str, object],
    search_manifest: dict[str, object],
    run_stats: dict[str, object],
    state_artifact: dict[str, Any],
    student_metadata: dict[str, Any],
    reflection_metadata: dict[str, Any],
    checkpoint_receipt: dict[str, Any] | None = None,
    warm_start_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy trusted source program and write canonical top-level GEPA manifest.json."""

    source_dir = out_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    resolved_program = Path(program_path).resolve()
    copied_program = source_dir / resolved_program.name
    copied_program.write_bytes(resolved_program.read_bytes())

    gepa_section: dict[str, Any] = {
        "metric": metric,
        "output_weights": weights,
        "auto": auto,
        "max_metric_calls": max_metric_calls,
        "max_full_evals": max_full_evals,
        "seed": seed,
        "gepa_git_rev": gepa_git_rev,
        "proposal_config": proposal_manifest,
        "search_config": search_manifest,
        "run_stats": run_stats,
        "metric_budget_semantics": "iteration_boundary_stop_threshold_not_hard_ceiling",
        "persistence_format": GEPA_STATE_SCHEMA_VERSION,
        "serialization": GEPA_SERIALIZATION_MODE,
        "state_artifact": state_artifact,
    }
    if checkpoint_receipt is not None:
        gepa_section["checkpoint"] = checkpoint_receipt
    if warm_start_info is not None:
        gepa_section["warm_start"] = warm_start_info

    manifest: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dspy_version": dspy_version,
        "gepa_version": gepa_version,
        "dspx_version": dspx_ver,
        "python": python_env(),
        "program": {
            "path": str(resolved_program),
            "sha256": sha256_file(resolved_program),
            "copied_to": str(copied_program),
        },
        "dataset": {
            "train": {
                "path": str(Path(train_path)),
                "sha256": sha256_file(Path(train_path)),
                "nrows_cap": nrows,
                "nrows_loaded": train_count,
            },
            "val": (
                {
                    "path": str(Path(val_path)),
                    "sha256": sha256_file(Path(val_path)),
                    "nrows_cap": nrows,
                    "nrows_loaded": val_count,
                }
                if val_path is not None
                else None
            ),
        },
        "io": {"inputs": in_keys, "outputs": out_keys},
        "gepa": gepa_section,
        "providers": {
            "student": student_metadata,
            "reflection": reflection_metadata,
        },
        "output_payload": optimizer_output_payload_inventory(out_dir),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest
