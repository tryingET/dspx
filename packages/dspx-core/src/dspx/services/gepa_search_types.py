# summary: "Validated GEPA main sub-config dataclasses for merge, frontier, stoppers, reflection, and checkpoints."
# read_when:
#   - "Changing GEPA merge, frontier/selection, stopper, reflection, or checkpoint field validation."

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from typing import Any, Literal

FrontierMode = Literal["instance", "objective", "hybrid", "cartesian"]
CandidateSelectionMode = Literal[
    "pareto", "current_best", "epsilon_greedy", "top_k_pareto"
]
ValEvalPolicyMode = Literal["full_eval"]
ReflectionMode = Literal["default", "combee"]
ComponentSelectorMode = Literal["round_robin", "all"]
DatasetEnricherMode = Literal["none", "score-summary", "program-hook"]

_FRONTIER_MODES = frozenset({"instance", "objective", "hybrid", "cartesian"})
_CANDIDATE_SELECTION_MODES = frozenset(
    {"pareto", "current_best", "epsilon_greedy", "top_k_pareto"}
)
_VAL_EVAL_POLICY_MODES = frozenset({"full_eval"})
_REFLECTION_MODES = frozenset({"default", "combee"})
_COMPONENT_SELECTORS = frozenset({"round_robin", "all"})
_DATASET_ENRICHER_MODES = frozenset({"none", "score-summary", "program-hook"})

_MAX_MERGE_INVOCATIONS = 64
_MAX_MERGE_OVERLAP_FLOOR = 256
_MAX_MINIBATCH_SIZE = 128
_MAX_COMBEE_DUPLICATION = 8
_MAX_STOPPER_COUNT = 10_000
_MAX_TIMEOUT_SECONDS = 86_400.0
_MAX_TEMPLATE_CHARS = 65_536

_MERGE_KEYS = frozenset(
    {"use_merge", "max_merge_invocations", "merge_val_overlap_floor"}
)
_FRONTIER_KEYS = frozenset(
    {
        "frontier_type",
        "candidate_selection_strategy",
        "val_evaluation_policy",
        "cache_evaluation",
    }
)
_STOPPER_KEYS = frozenset(
    {
        "no_improvement_patience",
        "score_threshold",
        "timeout_seconds",
        "max_tracked_candidates",
        "max_candidate_proposals",
    }
)
_REFLECTION_KEYS = frozenset(
    {
        "mode",
        "reflection_minibatch_size",
        "skip_perfect_score",
        "component_selector",
        "combee_duplication_factor",
        "combee_batch_reflection",
        "combee_aggregation_prompt_template",
        "reflection_prompt_template",
        "dataset_enricher",
    }
)
_CHECKPOINT_KEYS = frozenset(
    {"run_dir", "resume", "write_agent_state", "resume_from_state"}
)


def require_exact_mapping(
    raw: object, expected_keys: frozenset[str], label: str
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} shape drifted")
    normalized = {str(k): v for k, v in raw.items()}
    if len(normalized) != len(raw) or set(normalized) != expected_keys:
        raise ValueError(f"{label} shape drifted")
    return normalized


def _require_bool(name: str, value: object) -> None:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")


def _require_int_range(name: str, value: object, low: int, high: int) -> None:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    if value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}")


def _require_optional_int_range(name: str, value: object, low: int, high: int) -> None:
    if value is not None:
        _require_int_range(name, value, low, high)


def _require_optional_finite_float(
    name: str,
    value: object,
    *,
    strictly_positive: bool = False,
    maximum: float | None = None,
) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite")
    if strictly_positive and numeric <= 0.0:
        raise ValueError(f"{name} must be > 0")
    if maximum is not None and numeric > maximum:
        raise ValueError(f"{name} must be <= {maximum}")


def _validate_template(name: str, template: str | None) -> None:
    if template is None:
        return
    if type(template) is not str or not template.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if len(template) > _MAX_TEMPLATE_CHARS:
        raise ValueError(f"{name} exceeds {_MAX_TEMPLATE_CHARS}-character limit")
    if "<curr_param>" not in template or "<side_info>" not in template:
        raise ValueError(
            f"{name} must include both '<curr_param>' and '<side_info>' placeholders"
        )


@dataclass(frozen=True)
class GEPAMergeConfig:
    """Validated GEPA Pareto-merge settings."""

    use_merge: bool = True
    max_merge_invocations: int = 5
    merge_val_overlap_floor: int = 5

    def __post_init__(self) -> None:
        _require_bool("use_merge", self.use_merge)
        _require_int_range(
            "max_merge_invocations",
            self.max_merge_invocations,
            0,
            _MAX_MERGE_INVOCATIONS,
        )
        _require_int_range(
            "merge_val_overlap_floor",
            self.merge_val_overlap_floor,
            1,
            _MAX_MERGE_OVERLAP_FLOOR,
        )
        if self.use_merge and self.max_merge_invocations == 0:
            raise ValueError(
                "use_merge=True requires max_merge_invocations >= 1; set use_merge=False to disable merging"
            )

    def to_dict(self) -> dict[str, object]:
        return {
            "use_merge": self.use_merge,
            "max_merge_invocations": self.max_merge_invocations,
            "merge_val_overlap_floor": self.merge_val_overlap_floor,
        }

    @classmethod
    def from_dict(cls, raw: object) -> GEPAMergeConfig:
        data = require_exact_mapping(raw, _MERGE_KEYS, "GEPAMergeConfig")
        return cls(
            use_merge=data["use_merge"],
            max_merge_invocations=data["max_merge_invocations"],
            merge_val_overlap_floor=data["merge_val_overlap_floor"],
        )


@dataclass(frozen=True)
class GEPAFrontierConfig:
    """Validated Pareto frontier, candidate selection, eval policy, and caching settings."""

    frontier_type: FrontierMode = "instance"
    candidate_selection_strategy: CandidateSelectionMode = "pareto"
    val_evaluation_policy: ValEvalPolicyMode = "full_eval"
    cache_evaluation: bool = False

    def __post_init__(self) -> None:
        if (
            type(self.frontier_type) is not str
            or self.frontier_type not in _FRONTIER_MODES
        ):
            raise ValueError(f"unsupported frontier_type: {self.frontier_type}")
        if (
            type(self.candidate_selection_strategy) is not str
            or self.candidate_selection_strategy not in _CANDIDATE_SELECTION_MODES
        ):
            raise ValueError(
                f"unsupported candidate_selection_strategy: {self.candidate_selection_strategy}"
            )
        if (
            type(self.val_evaluation_policy) is not str
            or self.val_evaluation_policy not in _VAL_EVAL_POLICY_MODES
        ):
            raise ValueError(
                f"unsupported val_evaluation_policy: {self.val_evaluation_policy}"
            )
        _require_bool("cache_evaluation", self.cache_evaluation)

    def to_dict(self) -> dict[str, object]:
        return {
            "frontier_type": self.frontier_type,
            "candidate_selection_strategy": self.candidate_selection_strategy,
            "val_evaluation_policy": self.val_evaluation_policy,
            "cache_evaluation": self.cache_evaluation,
        }

    @classmethod
    def from_dict(cls, raw: object) -> GEPAFrontierConfig:
        data = require_exact_mapping(raw, _FRONTIER_KEYS, "GEPAFrontierConfig")
        return cls(
            frontier_type=data["frontier_type"],
            candidate_selection_strategy=data["candidate_selection_strategy"],
            val_evaluation_policy=data["val_evaluation_policy"],
            cache_evaluation=data["cache_evaluation"],
        )


@dataclass(frozen=True)
class GEPAStopperConfig:
    """Validated early-stopping conditions composed additively with metric budget."""

    no_improvement_patience: int | None = None
    score_threshold: float | None = None
    timeout_seconds: float | None = None
    max_tracked_candidates: int | None = None
    max_candidate_proposals: int | None = None

    def __post_init__(self) -> None:
        _require_optional_int_range(
            "no_improvement_patience",
            self.no_improvement_patience,
            1,
            _MAX_STOPPER_COUNT,
        )
        _require_optional_finite_float("score_threshold", self.score_threshold)
        _require_optional_finite_float(
            "timeout_seconds",
            self.timeout_seconds,
            strictly_positive=True,
            maximum=_MAX_TIMEOUT_SECONDS,
        )
        _require_optional_int_range(
            "max_tracked_candidates", self.max_tracked_candidates, 1, _MAX_STOPPER_COUNT
        )
        _require_optional_int_range(
            "max_candidate_proposals",
            self.max_candidate_proposals,
            1,
            _MAX_STOPPER_COUNT,
        )

    def build_stoppers(self) -> list[Any]:
        requested: list[tuple[str, Any]] = []
        if self.no_improvement_patience is not None:
            requested.append(("NoImprovementStopper", self.no_improvement_patience))
        if self.score_threshold is not None:
            requested.append(("ScoreThresholdStopper", float(self.score_threshold)))
        if self.timeout_seconds is not None:
            requested.append(("TimeoutStopCondition", float(self.timeout_seconds)))
        if self.max_tracked_candidates is not None:
            requested.append(
                ("MaxTrackedCandidatesStopper", self.max_tracked_candidates)
            )
        if self.max_candidate_proposals is not None:
            requested.append(
                ("MaxCandidateProposalsStopper", self.max_candidate_proposals)
            )
        if not requested:
            return []
        import gepa.utils.stop_condition as stop_mod
        from dspx.services.gepa_checkpoint_custody import require_gepa_main_capability

        stoppers: list[Any] = []
        for cls_name, value in requested:
            stopper_cls = getattr(stop_mod, cls_name, None)
            if stopper_cls is None:
                require_gepa_main_capability("stoppers")
                raise AssertionError(f"missing GEPA stopper: {cls_name}")
            stoppers.append(stopper_cls(value))
        return stoppers

    def to_dict(self) -> dict[str, object]:
        return {
            "no_improvement_patience": self.no_improvement_patience,
            "score_threshold": (
                float(self.score_threshold)
                if self.score_threshold is not None
                else None
            ),
            "timeout_seconds": (
                float(self.timeout_seconds)
                if self.timeout_seconds is not None
                else None
            ),
            "max_tracked_candidates": self.max_tracked_candidates,
            "max_candidate_proposals": self.max_candidate_proposals,
        }

    @classmethod
    def from_dict(cls, raw: object) -> GEPAStopperConfig:
        data = require_exact_mapping(raw, _STOPPER_KEYS, "GEPAStopperConfig")
        return cls(
            no_improvement_patience=data["no_improvement_patience"],
            score_threshold=data["score_threshold"],
            timeout_seconds=data["timeout_seconds"],
            max_tracked_candidates=data["max_tracked_candidates"],
            max_candidate_proposals=data["max_candidate_proposals"],
        )


@dataclass(frozen=True)
class GEPAReflectionConfig:
    """Validated reflection mode (default or ComBEE), templates, and dataset enrichment."""

    mode: ReflectionMode = "default"
    reflection_minibatch_size: int = 3
    skip_perfect_score: bool = True
    component_selector: ComponentSelectorMode = "round_robin"
    combee_duplication_factor: int = 2
    combee_batch_reflection: bool = True
    combee_aggregation_prompt_template: str | None = None
    reflection_prompt_template: str | None = None
    dataset_enricher: DatasetEnricherMode = "none"

    def __post_init__(self) -> None:
        if type(self.mode) is not str or self.mode not in _REFLECTION_MODES:
            raise ValueError(f"unsupported reflection mode: {self.mode}")
        _require_int_range(
            "reflection_minibatch_size",
            self.reflection_minibatch_size,
            1,
            _MAX_MINIBATCH_SIZE,
        )
        _require_bool("skip_perfect_score", self.skip_perfect_score)
        if (
            type(self.component_selector) is not str
            or self.component_selector not in _COMPONENT_SELECTORS
        ):
            raise ValueError(
                f"unsupported component_selector: {self.component_selector}"
            )
        _require_int_range(
            "combee_duplication_factor",
            self.combee_duplication_factor,
            1,
            _MAX_COMBEE_DUPLICATION,
        )
        _require_bool("combee_batch_reflection", self.combee_batch_reflection)
        _validate_template(
            "combee_aggregation_prompt_template",
            self.combee_aggregation_prompt_template,
        )
        _validate_template(
            "reflection_prompt_template", self.reflection_prompt_template
        )
        if (
            type(self.dataset_enricher) is not str
            or self.dataset_enricher not in _DATASET_ENRICHER_MODES
        ):
            raise ValueError(f"unsupported dataset_enricher: {self.dataset_enricher}")
        if self.mode != "combee" and (
            self.combee_duplication_factor != 2
            or self.combee_batch_reflection is not True
            or self.combee_aggregation_prompt_template is not None
        ):
            raise ValueError("combee_* parameters require reflection mode='combee'")

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "reflection_minibatch_size": self.reflection_minibatch_size,
            "skip_perfect_score": self.skip_perfect_score,
            "component_selector": self.component_selector,
            "combee_duplication_factor": self.combee_duplication_factor,
            "combee_batch_reflection": self.combee_batch_reflection,
            "combee_aggregation_prompt_template": self.combee_aggregation_prompt_template,
            "reflection_prompt_template": self.reflection_prompt_template,
            "dataset_enricher": self.dataset_enricher,
        }

    @classmethod
    def from_dict(cls, raw: object) -> GEPAReflectionConfig:
        data = require_exact_mapping(raw, _REFLECTION_KEYS, "GEPAReflectionConfig")
        return cls(
            mode=data["mode"],
            reflection_minibatch_size=data["reflection_minibatch_size"],
            skip_perfect_score=data["skip_perfect_score"],
            component_selector=data["component_selector"],
            combee_duplication_factor=data["combee_duplication_factor"],
            combee_batch_reflection=data["combee_batch_reflection"],
            combee_aggregation_prompt_template=data[
                "combee_aggregation_prompt_template"
            ],
            reflection_prompt_template=data["reflection_prompt_template"],
            dataset_enricher=data["dataset_enricher"],
        )


@dataclass(frozen=True)
class GEPACheckpointConfig:
    """Validated resumable run_dir and pickle-free JSON warm-start settings."""

    run_dir: str | None = None
    resume: bool = False
    write_agent_state: bool = False
    resume_from_state: str | None = None

    def __post_init__(self) -> None:
        if self.run_dir is not None and (
            type(self.run_dir) is not str or not self.run_dir.strip()
        ):
            raise ValueError("checkpoint run_dir must be a non-empty path string")
        _require_bool("resume", self.resume)
        _require_bool("write_agent_state", self.write_agent_state)
        if self.resume_from_state is not None and (
            type(self.resume_from_state) is not str
            or not self.resume_from_state.strip()
        ):
            raise ValueError("resume_from_state must be a non-empty path string")
        if self.resume and self.run_dir is None:
            raise ValueError("resume=True requires checkpoint run_dir")
        if self.write_agent_state and self.run_dir is None:
            raise ValueError("write_agent_state=True requires checkpoint run_dir")
        if self.resume and self.resume_from_state is not None:
            raise ValueError("resume=True and resume_from_state are mutually exclusive")

    def to_dict(self) -> dict[str, object]:
        return {
            "run_dir": self.run_dir,
            "resume": self.resume,
            "write_agent_state": self.write_agent_state,
            "resume_from_state": self.resume_from_state,
        }

    @classmethod
    def from_dict(cls, raw: object) -> GEPACheckpointConfig:
        data = require_exact_mapping(raw, _CHECKPOINT_KEYS, "GEPACheckpointConfig")
        return cls(
            run_dir=data["run_dir"],
            resume=data["resume"],
            write_agent_state=data["write_agent_state"],
            resume_from_state=data["resume_from_state"],
        )
