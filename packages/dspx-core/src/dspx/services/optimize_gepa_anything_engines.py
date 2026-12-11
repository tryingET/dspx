# summary: "LiteLLM-free Best-of-N engine and pickle-free JSON artifact persistence for GEPA optimize_anything."
# read_when:
#   - "Changing DSPxBestOfNEngine or optimize_anything JSON state/manifest persistence."

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Literal

from dspx.services.gepa_checkpoint_custody import installed_gepa_git_rev
from dspx.services.optimize_gepa_manifest import (
    distribution_version,
    dspx_version,
    python_env,
)
from dspx.services.optimize_gepa_state import (
    GEPA_SERIALIZATION_MODE,
    assert_no_pickle_artifacts,
    optimizer_output_payload_inventory,
)

OPTIMIZE_ANYTHING_STATE_SCHEMA = "dspx-gepa-optimize-anything-state-v1"
OPTIMIZE_ANYTHING_STATE_FILENAME = "optimize_anything_state.json"
OptimizeAnythingEngineName = Literal["gepa", "best_of_n"]

_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+-]*\n(.*?)```", re.DOTALL)
_BEST_OF_N_TEMPLATE = """You are writing a single candidate solution to the task below.

{sections}## Output format
Respond with a single fenced code block. Place your full final solution
between the fences and write nothing else outside the block.
"""


def parse_fenced_candidate(response: str | None) -> str | None:
    if not response:
        return None
    match = _FENCE_RE.search(response)
    if match:
        return match.group(1).rstrip("\n")
    stripped = response.strip()
    return stripped or None


class DSPxBestOfNEngine:
    """LiteLLM-free Best-of-N engine implementing GEPA's optimize_anything Engine protocol."""

    name = "best_of_n"

    def __init__(
        self,
        *,
        lm: Callable[[str], str],
        max_n: int | None = None,
        stop_at_score: float | None = None,
    ) -> None:
        if max_n is not None and (type(max_n) is not int or max_n < 1 or max_n > 1024):
            raise ValueError("max_n must be an integer between 1 and 1024")
        self._lm = lm
        self.max_n = max_n
        self.stop_at_score = stop_at_score

    def run(self, task: Any, server: Any) -> Any:
        from gepa.oa.budget import BudgetExhausted
        from gepa.oa.engine import Result
        from gepa.oa.task import seed_as_text

        sections = ""
        if task.objective:
            sections += f"## Objective\n{task.objective}\n\n"
        if task.background:
            sections += f"## Background\n{task.background}\n\n"
        if task.seed_candidate:
            sections += f"## Seed candidate\n```\n{task.seed_candidate}\n```\n\n"
        prompt = _BEST_OF_N_TEMPLATE.format(sections=sections)

        budget = server.budget
        best_score = float("-inf")
        best_candidate = seed_as_text(task.seed_candidate)
        eval_log: list[dict[str, Any]] = []
        n_samples = 0
        n_parse_failures = 0

        while True:
            if self.max_n is not None and n_samples >= self.max_n:
                break
            if (
                budget.max_evals is not None
                and budget.remaining is not None
                and budget.remaining <= 0
            ):
                break
            response = self._lm(prompt)
            n_samples += 1
            candidate = parse_fenced_candidate(response)
            if candidate is None:
                n_parse_failures += 1
                eval_log.append({"sample": n_samples, "parse_failed": True})
                continue

            examples = task.train_set or task.val_set
            try:
                if examples:
                    scores = [
                        float(server.evaluate(candidate, ex)[0]) for ex in examples
                    ]
                    score = sum(scores) / len(scores) if scores else float("-inf")
                else:
                    score = float(server.evaluate(candidate)[0])
            except BudgetExhausted:
                break

            if score > best_score:
                best_score = score
                best_candidate = candidate
            eval_log.append(
                {
                    "sample": n_samples,
                    "score": score,
                    "best_score": best_score,
                    "candidate_len": len(candidate),
                }
            )
            if self.stop_at_score is not None and best_score >= self.stop_at_score:
                break

        if best_score == float("-inf"):
            best_score = 0.0
        return Result(
            best_candidate=best_candidate,
            best_score=best_score,
            total_evals=int(budget.used),
            eval_log=eval_log,
            metadata={
                "adapter_cost": 0.0,
                "n_samples": n_samples,
                "n_parse_failures": n_parse_failures,
                "engine": self.name,
            },
        )

    def process_result(self, result: Any, output_dir: Path | None) -> None:
        del result, output_dir


def sanitize_metadata(raw: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[str(key)] = value
        elif isinstance(value, (list, dict)):
            try:
                json.dumps(value)
                out[str(key)] = value
            except TypeError:
                out[str(key)] = str(value)
    return out


def persist_optimize_anything_artifacts(
    *,
    out_dir: Path,
    engine: OptimizeAnythingEngineName,
    gepa_result: Any,
    best_candidate: str | dict[str, str],
    best_score: float,
    total_evals: int,
    reflection_metadata: dict[str, Any],
    proposal_manifest: dict[str, object],
    search_manifest: dict[str, object],
    event_counts: dict[str, object],
    metadata: dict[str, Any],
    checkpoint_receipt: dict[str, Any] | None,
    objective: str | None,
    seed: int,
    max_evals: int,
) -> None:
    """Persist pickle-free optimize_anything JSON state and advisory local manifest."""

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    assert_no_pickle_artifacts(out_dir)

    candidates = list(getattr(gepa_result, "candidates", []) or [])
    scores = [
        float(s) for s in (getattr(gepa_result, "val_aggregate_scores", []) or [])
    ]
    candidate_hashes = [
        hashlib.sha256(
            json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        for item in candidates[:256]
    ]
    state_payload: dict[str, Any] = {
        "schema_version": OPTIMIZE_ANYTHING_STATE_SCHEMA,
        "serialization": GEPA_SERIALIZATION_MODE,
        "engine": engine,
        "best_candidate": best_candidate,
        "best_score": best_score,
        "total_evals": total_evals,
        "candidate_count": len(candidates),
        "candidate_hashes": candidate_hashes,
        "val_aggregate_scores": scores[:256],
        "metadata": metadata,
    }
    state_bytes = (
        json.dumps(state_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    (out_dir / OPTIMIZE_ANYTHING_STATE_FILENAME).write_bytes(state_bytes)
    assert_no_pickle_artifacts(out_dir)

    manifest: dict[str, Any] = {
        "schema_version": "dspx-gepa-optimize-anything-manifest-v1",
        "authority_status": "advisory_local_evidence_only",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "gepa_version": distribution_version("gepa"),
        "gepa_git_rev": installed_gepa_git_rev(),
        "dspx_version": dspx_version(),
        "python": python_env(),
        "optimize_anything": {
            "engine": engine,
            "objective": objective,
            "seed": seed,
            "max_evals": max_evals,
            "best_score": best_score,
            "total_evals": total_evals,
            "candidate_count": len(candidates),
            "serialization": GEPA_SERIALIZATION_MODE,
            "state_file": OPTIMIZE_ANYTHING_STATE_FILENAME,
            "state_sha256": hashlib.sha256(state_bytes).hexdigest(),
            "proposal_config": proposal_manifest,
            "search_config": search_manifest,
            "event_counts": event_counts,
            "checkpoint": checkpoint_receipt,
        },
        "providers": {"reflection": reflection_metadata},
        "output_payload": optimizer_output_payload_inventory(out_dir),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
