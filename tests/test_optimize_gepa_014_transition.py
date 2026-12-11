# summary: "Pins the DSPy 3.5.0 + gepa@a1c0d033 (main) agreement, zero-LiteLLM posture, and capability surface."
# read_when:
#   - "Changing the GEPA git pin, DSPy version, or adopted GEPA main capabilities."

from __future__ import annotations

import inspect
import json
from importlib.metadata import PackageNotFoundError, distribution, requires, version
from pathlib import Path
import tomllib

EXPECTED_GEPA_GIT_REV = "a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47"


def test_gepa_main_pin_is_locked_without_override_or_litellm() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))

    assert "override-dependencies" not in project["tool"]["uv"]
    gepa_source = project["tool"]["uv"]["sources"]["gepa"]
    assert gepa_source == {
        "git": "https://github.com/gepa-ai/gepa.git",
        "rev": EXPECTED_GEPA_GIT_REV,
    }

    lock = tomllib.loads((repo_root / "uv.lock").read_text(encoding="utf-8"))
    gepa_rows = [row for row in lock["package"] if row["name"] == "gepa"]
    assert len(gepa_rows) == 1
    assert gepa_rows[0]["version"] == "0.1.4"
    assert EXPECTED_GEPA_GIT_REV in str(gepa_rows[0]["source"]["git"])

    assert version("dspy") == "3.5.0"
    assert version("gepa") == "0.1.4"

    direct_url_raw = distribution("gepa").read_text("direct_url.json")
    assert direct_url_raw is not None
    direct_url = json.loads(direct_url_raw)
    assert direct_url["vcs_info"]["commit_id"] == EXPECTED_GEPA_GIT_REV

    dspy_gepa_requirements = [
        requirement
        for requirement in requires("dspy") or ()
        if requirement.lower().startswith("gepa")
        and 'extra == "dev"' not in requirement
    ]
    assert dspy_gepa_requirements == ['gepa<0.2.0,>=0.1.4; python_version < "3.15"']

    for forbidden in ("litellm", "dspy-ai", "tryinget-dspy-lm-auth"):
        try:
            distribution(forbidden)
        except PackageNotFoundError:
            pass
        else:
            raise AssertionError(f"forbidden distribution is installed: {forbidden}")


def test_gepa_main_full_capability_surface_is_available() -> None:
    from gepa import optimize
    from gepa.optimize_anything import (
        AutoResearchEngine,
        BestOfNEngine,
        EngineConfig,
        GEPAConfig,
        GepaEngine,
        MergeConfig,
        MetaHarnessEngine,
        OptimizeAnythingConfig,
        ReflectionConfig,
        optimize_anything,
    )
    from gepa.proposer.reflective_mutation.combee import ComBEEReflectionLM
    from gepa.proposer.reflective_mutation.reflection_lm import (
        BatchReflectionLM,
        ReflectionLM,
        ReflectionProposal,
    )
    from gepa.strategies.proposal_sampling import (
        IndependentSampling,
        PxNSampling,
        SameParentSampling,
        SingleMutationSampling,
    )
    from gepa.strategies.proposal_selection import (
        AllImprovements,
        BestImprovement,
        TopKImprovements,
    )
    from gepa.utils.stop_condition import (
        CompositeStopper,
        FileStopper,
        MaxCandidateProposalsStopper,
        MaxMetricCallsStopper,
        MaxTrackedCandidatesStopper,
        NoImprovementStopper,
        ScoreThresholdStopper,
        TimeoutStopCondition,
    )

    parameters = inspect.signature(optimize).parameters
    assert {
        "max_reflection_cost",
        "callbacks",
        "sampling_strategy",
        "selection_strategy",
        "reflection_strategy",
        "acceptance_criterion",
        "reflective_dataset_enricher",
        "write_agent_state",
        "frontier_type",
        "candidate_selection_strategy",
        "use_merge",
        "max_merge_invocations",
        "merge_val_overlap_floor",
        "cache_evaluation",
        "stop_callbacks",
        "run_dir",
    } <= parameters.keys()

    assert SameParentSampling(2).n == 2
    assert IndependentSampling(2).n == 2
    assert PxNSampling(2, 3).p == 2
    assert PxNSampling(2, 3).n == 3
    assert SingleMutationSampling is not None
    assert AllImprovements is not None
    assert BestImprovement is not None
    assert TopKImprovements(2).k == 2
    assert ReflectionLM is not None
    assert BatchReflectionLM is not None
    assert ComBEEReflectionLM is not None
    assert ReflectionProposal(new_texts={"instruction": "bounded"}).new_texts == {
        "instruction": "bounded"
    }
    assert all(
        cls is not None
        for cls in (
            optimize_anything,
            OptimizeAnythingConfig,
            GEPAConfig,
            EngineConfig,
            ReflectionConfig,
            MergeConfig,
            GepaEngine,
            BestOfNEngine,
            AutoResearchEngine,
            MetaHarnessEngine,
            CompositeStopper,
            FileStopper,
            MaxCandidateProposalsStopper,
            MaxMetricCallsStopper,
            MaxTrackedCandidatesStopper,
            NoImprovementStopper,
            ScoreThresholdStopper,
            TimeoutStopCondition,
        )
    )
