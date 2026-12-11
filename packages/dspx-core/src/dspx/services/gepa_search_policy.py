# summary: "Top-level GEPA search policy translating validated DSPx configs to DSPy/GEPA options."
# read_when:
#   - "Changing GEPA search config composition, ComBEE wiring, enricher dispatch, or manifest serialization."

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
import random
from typing import Any

from dspx.services.gepa_checkpoint_custody import (
    DSPxReflectionCallable,
    ScoreSummaryEnricher,
    require_gepa_main_capability,
)
from dspx.services.gepa_search_types import (
    CandidateSelectionMode,
    ComponentSelectorMode,
    DatasetEnricherMode,
    FrontierMode,
    GEPACheckpointConfig,
    GEPAFrontierConfig,
    GEPAMergeConfig,
    GEPAReflectionConfig,
    GEPAStopperConfig,
    ReflectionMode,
    ValEvalPolicyMode,
    require_exact_mapping,
)

__all__ = [
    "CandidateSelectionMode",
    "ComponentSelectorMode",
    "DSPxReflectionStrategyProposer",
    "DatasetEnricherMode",
    "FrontierMode",
    "GEPACheckpointConfig",
    "GEPAFrontierConfig",
    "GEPAMergeConfig",
    "GEPAReflectionConfig",
    "GEPASearchConfig",
    "GEPAStopperConfig",
    "ReflectionMode",
    "ValEvalPolicyMode",
]


class DSPxReflectionStrategyProposer:
    """Adapt a GEPA ReflectionLM (ComBEE or templated stateless) as DSPy's instruction_proposer."""

    def __init__(
        self,
        strategy: Any,
        *,
        receipt_callback: Any | None = None,
        is_combee: bool = False,
    ) -> None:
        self._strategy = strategy
        self._receipt_callback = receipt_callback
        self._is_combee = is_combee

    def __call__(
        self,
        candidate: dict[str, str],
        reflective_dataset: Mapping[str, Sequence[Mapping[str, Any]]],
        components_to_update: list[str],
    ) -> dict[str, str]:
        proposal, next_strategy = self._strategy.reflect(
            candidate, reflective_dataset, components_to_update
        )
        self._strategy = next_strategy
        if self._is_combee and self._receipt_callback is not None:
            record = getattr(self._receipt_callback, "record_combee_proposal", None)
            if callable(record):
                record(getattr(proposal, "metadata", None))
        return dict(proposal.new_texts)


_SEARCH_CONFIG_KEYS = frozenset(
    {"merge", "frontier", "stoppers", "reflection", "checkpoint"}
)


@dataclass(frozen=True)
class GEPASearchConfig:
    """Complete validated GEPA main search, reflection, stopper, and checkpoint config."""

    merge: GEPAMergeConfig = field(default_factory=GEPAMergeConfig)
    frontier: GEPAFrontierConfig = field(default_factory=GEPAFrontierConfig)
    stoppers: GEPAStopperConfig = field(default_factory=GEPAStopperConfig)
    reflection: GEPAReflectionConfig = field(default_factory=GEPAReflectionConfig)
    checkpoint: GEPACheckpointConfig = field(default_factory=GEPACheckpointConfig)

    def __post_init__(self) -> None:
        if not isinstance(self.merge, GEPAMergeConfig):
            raise ValueError("merge must be a GEPAMergeConfig")
        if not isinstance(self.frontier, GEPAFrontierConfig):
            raise ValueError("frontier must be a GEPAFrontierConfig")
        if not isinstance(self.stoppers, GEPAStopperConfig):
            raise ValueError("stoppers must be a GEPAStopperConfig")
        if not isinstance(self.reflection, GEPAReflectionConfig):
            raise ValueError("reflection must be a GEPAReflectionConfig")
        if not isinstance(self.checkpoint, GEPACheckpointConfig):
            raise ValueError("checkpoint must be a GEPACheckpointConfig")

    def to_dict(self) -> dict[str, object]:
        return {
            "merge": self.merge.to_dict(),
            "frontier": self.frontier.to_dict(),
            "stoppers": self.stoppers.to_dict(),
            "reflection": self.reflection.to_dict(),
            "checkpoint": self.checkpoint.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: object) -> GEPASearchConfig:
        data = require_exact_mapping(raw, _SEARCH_CONFIG_KEYS, "GEPASearchConfig")
        return cls(
            merge=GEPAMergeConfig.from_dict(data["merge"]),
            frontier=GEPAFrontierConfig.from_dict(data["frontier"]),
            stoppers=GEPAStopperConfig.from_dict(data["stoppers"]),
            reflection=GEPAReflectionConfig.from_dict(data["reflection"]),
            checkpoint=GEPACheckpointConfig.from_dict(data["checkpoint"]),
        )

    def to_manifest(self) -> dict[str, object]:
        stoppers_list = self.stoppers.build_stoppers()
        return {
            "schema_version": "dspx-gepa-search-config-v1",
            "merge": self.merge.to_dict(),
            "frontier": self.frontier.to_dict(),
            "stoppers": {
                **self.stoppers.to_dict(),
                "active_stopper_types": [type(s).__name__ for s in stoppers_list],
            },
            "reflection": {
                **self.reflection.to_dict(),
                "has_custom_reflection_prompt_template": (
                    self.reflection.reflection_prompt_template is not None
                ),
                "has_custom_combee_aggregation_template": (
                    self.reflection.combee_aggregation_prompt_template is not None
                ),
                "reflection_prompt_template": None,
                "combee_aggregation_prompt_template": None,
            },
            "checkpoint": self.checkpoint.to_dict(),
        }

    def resolve_dataset_enricher(
        self,
        *,
        program_enricher: Any | None = None,
        custom_enricher: Any | None = None,
    ) -> Any | None:
        if custom_enricher is not None:
            if not callable(custom_enricher):
                raise ValueError("reflective_dataset_enricher must be callable")
            return custom_enricher
        if self.reflection.dataset_enricher == "score-summary":
            return ScoreSummaryEnricher()
        if self.reflection.dataset_enricher == "program-hook":
            if program_enricher is None or not callable(program_enricher):
                raise ValueError(
                    "dataset_enricher='program-hook' requires the program module "
                    "to export callable enrich_reflective_dataset(...)"
                )
            return program_enricher
        return None

    def build_dspy_gepa_options(
        self,
        *,
        terminal_reflection_lm: Any,
        seed: int = 0,
        receipt_callback: Any | None = None,
        program_enricher: Any | None = None,
        custom_enricher: Any | None = None,
        resolved_run_dir: Path | None = None,
        custom_val_evaluation_policy: Any | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Build (direct DSPy GEPA kwargs, nested gepa_kwargs) from validated config."""

        direct: dict[str, Any] = {
            "use_merge": self.merge.use_merge,
            "max_merge_invocations": (
                self.merge.max_merge_invocations if self.merge.use_merge else 0
            ),
            "candidate_selection_strategy": self.frontier.candidate_selection_strategy,
            "reflection_minibatch_size": self.reflection.reflection_minibatch_size,
            "skip_perfect_score": self.reflection.skip_perfect_score,
            "component_selector": self.reflection.component_selector,
        }
        if resolved_run_dir is not None:
            direct["log_dir"] = str(resolved_run_dir)

        nested: dict[str, Any] = {
            "frontier_type": self.frontier.frontier_type,
            "merge_val_overlap_floor": self.merge.merge_val_overlap_floor,
            "val_evaluation_policy": (
                custom_val_evaluation_policy
                if custom_val_evaluation_policy is not None
                else self.frontier.val_evaluation_policy
            ),
            "cache_evaluation": self.frontier.cache_evaluation,
            "use_cloudpickle": False,
        }

        stoppers = self.stoppers.build_stoppers()
        if stoppers:
            nested["stop_callbacks"] = stoppers

        # DSPy's DspyAdapter always defines propose_new_texts, so GEPA requires
        # ComBEE / custom reflection templates to be wired via instruction_proposer.
        if self.reflection.mode == "combee":
            require_gepa_main_capability("combee")
            from gepa.proposer.reflective_mutation.combee import ComBEEReflectionLM

            combee = ComBEEReflectionLM(
                lm=DSPxReflectionCallable(terminal_reflection_lm),
                reflection_prompt_template=self.reflection.reflection_prompt_template,
                aggregation_prompt_template=self.reflection.combee_aggregation_prompt_template,
                duplication_factor=self.reflection.combee_duplication_factor,
                rng=random.Random(seed),
                batch_reflection=self.reflection.combee_batch_reflection,
            )
            direct["instruction_proposer"] = DSPxReflectionStrategyProposer(
                combee, receipt_callback=receipt_callback, is_combee=True
            )
        elif self.reflection.reflection_prompt_template is not None:
            require_gepa_main_capability("stateless_reflection_lm")
            from gepa.proposer.reflective_mutation.reflection_lm import (
                StatelessReflectionLM,
            )

            stateless = StatelessReflectionLM(
                DSPxReflectionCallable(terminal_reflection_lm),
                self.reflection.reflection_prompt_template,
            )
            direct["instruction_proposer"] = DSPxReflectionStrategyProposer(stateless)

        enricher = self.resolve_dataset_enricher(
            program_enricher=program_enricher,
            custom_enricher=custom_enricher,
        )
        if enricher is not None:
            require_gepa_main_capability("reflective_dataset_enricher")
            nested["reflective_dataset_enricher"] = enricher

        if self.checkpoint.write_agent_state:
            require_gepa_main_capability("write_agent_state")
            nested["write_agent_state"] = True

        return direct, nested
