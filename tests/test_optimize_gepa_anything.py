# summary: "Offline tests for LiteLLM-free DSPx GEPA optimize_anything (GepaEngine, DSPxBestOfNEngine, CLI)."
# read_when:
#   - "Changing optimize_gepa_anything, DSPxBestOfNEngine, or `dspx optimize anything` CLI."

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from dspx.cli.dspx import app
from dspx.services.gepa_search_policy import (
    GEPACheckpointConfig,
    GEPAFrontierConfig,
    GEPAMergeConfig,
    GEPAReflectionConfig,
    GEPASearchConfig,
)
from dspx.services.optimize_gepa_anything import (
    OPTIMIZE_ANYTHING_STATE_FILENAME,
    OPTIMIZE_ANYTHING_STATE_SCHEMA,
    run_optimize_anything,
    run_optimize_anything_from_module,
)


def test_optimize_anything_gepa_single_task_and_pickle_free_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.chdir(tmp_path)

    def evaluate(candidate: str) -> tuple[float, dict[str, Any]]:
        score = min(1.0, len(candidate.strip()) / 20.0)
        return score, {
            "scores": {"length_score": score, "conciseness": max(0.0, 1.0 - score / 2)},
            "length": len(candidate),
            "hint": "make concise and clear",
        }

    out_dir = tmp_path / "oa_single"
    res = run_optimize_anything(
        "seed text",
        evaluator=evaluate,
        objective="Produce an informative short prompt.",
        background="Offline deterministic scoring by length.",
        engine="gepa",
        max_evals=6,
        seed=0,
        search_config=GEPASearchConfig(
            merge=GEPAMergeConfig(use_merge=True, max_merge_invocations=2),
            frontier=GEPAFrontierConfig(
                frontier_type="hybrid",
                candidate_selection_strategy="top_k_pareto",
                cache_evaluation=True,
            ),
            reflection=GEPAReflectionConfig(
                mode="combee",
                reflection_minibatch_size=2,
                dataset_enricher="score-summary",
            ),
        ),
        out_dir=out_dir,
    )

    assert res.engine == "gepa"
    assert isinstance(res.best_candidate, str)
    assert res.total_evals >= 1
    assert res.candidate_count >= 1
    # Must never pollute CWD with upstream outputs/ directory.
    assert not (tmp_path / "outputs").exists()
    # Out dir must be 100% pickle-free.
    assert not list(out_dir.rglob("*.pkl"))
    assert not list(out_dir.rglob("*.bin"))
    state = json.loads(
        (out_dir / OPTIMIZE_ANYTHING_STATE_FILENAME).read_text(encoding="utf-8")
    )
    assert state["schema_version"] == OPTIMIZE_ANYTHING_STATE_SCHEMA
    assert state["serialization"] == "json_only_no_pickle"
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["authority_status"] == "advisory_local_evidence_only"
    assert manifest["gepa_git_rev"] == "a1c0d0339aaac1b547448c3b7f0aa7eab63ecc47"
    assert manifest["output_payload"]["hash_algorithm"] == "sha256"


def test_optimize_anything_gepa_dict_seed_dataset_valset_and_held_out_test_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")

    def evaluate(
        candidate: dict[str, str], example: dict[str, str]
    ) -> tuple[float, dict[str, Any]]:
        combined = f"{candidate['system']} {candidate['style']} {example['q']}"
        score = 1.0 if example["want"] in combined else 0.25
        return score, {"q": example["q"], "score": score}

    res = run_optimize_anything(
        {"system": "answer concisely", "style": "plain"},
        evaluator=evaluate,
        dataset=[{"q": "alpha", "want": "alpha"}, {"q": "beta", "want": "beta"}],
        valset=[{"q": "gamma", "want": "gamma"}],
        test_set=[{"q": "delta", "want": "delta"}],
        objective="Answer accurately across all examples.",
        engine="gepa",
        max_evals=8,
        seed=0,
    )

    assert isinstance(res.best_candidate, dict)
    assert set(res.best_candidate) == {"system", "style"}
    assert "baseline_test_score" in res.metadata
    assert "test_score" in res.metadata


def test_optimize_anything_batch_evaluator_and_seedless_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")

    batch_calls: list[int] = []

    def batch_eval(pairs: list[tuple[Any, Any]]) -> list[tuple[float, dict[str, Any]]]:
        batch_calls.append(len(pairs))
        return [(0.5, {"batched": True}) for _ in pairs]

    res = run_optimize_anything(
        None,
        batch_evaluator=batch_eval,
        dataset=["ex1", "ex2"],
        objective="Bootstrap an initial candidate for batch scoring.",
        engine="gepa",
        max_evals=6,
        seed=0,
        out_dir=tmp_path / "oa_batch",
    )
    assert batch_calls and sum(batch_calls) >= 2
    assert isinstance(res.best_candidate, str)

    with pytest.raises(ValueError, match="seedless mode"):
        run_optimize_anything(None, evaluator=lambda c: 0.5, objective=None)


def test_optimize_anything_best_of_n_engine_zero_litellm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")

    seen: list[str] = []

    def evaluate(candidate: str) -> tuple[float, dict[str, Any]]:
        seen.append(candidate)
        return 0.75, {"seen": len(seen)}

    out_dir = tmp_path / "oa_bon"
    res = run_optimize_anything(
        "initial candidate",
        evaluator=evaluate,
        objective="Sample candidate solutions.",
        engine="best_of_n",
        max_evals=10,
        max_n=3,
        stop_at_score=0.95,
        seed=0,
        out_dir=out_dir,
    )
    assert res.engine == "best_of_n"
    assert len(seen) == 3
    assert res.best_score == 0.75
    assert (out_dir / OPTIMIZE_ANYTHING_STATE_FILENAME).is_file()
    assert not list(out_dir.rglob("*.bin"))


def test_optimize_anything_segregated_checkpoint_resume_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))

    mod_path = tmp_path / "oa_eval.py"
    mod_path.write_text(
        "\n".join(
            [
                "def seed_candidate():",
                "    return 'initial prompt'",
                "",
                "def evaluate(candidate):",
                "    return (0.6, {'len': len(candidate)})",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    ckpt_dir = tmp_path / "oa_ckpt"
    out_1 = tmp_path / "oa_out_1"
    out_2 = tmp_path / "oa_out_2"

    res1 = run_optimize_anything_from_module(
        evaluator_module=mod_path,
        objective="Improve prompt.",
        engine="gepa",
        max_evals=4,
        search_config=GEPASearchConfig(
            checkpoint=GEPACheckpointConfig(
                run_dir=str(ckpt_dir), resume=False, write_agent_state=True
            )
        ),
        out_dir=out_1,
    )
    assert res1.checkpoint_receipt is not None
    assert not list(out_1.rglob("*.bin"))

    res2 = run_optimize_anything_from_module(
        evaluator_module=mod_path,
        objective="Improve prompt.",
        engine="gepa",
        max_evals=6,
        search_config=GEPASearchConfig(
            checkpoint=GEPACheckpointConfig(
                run_dir=str(ckpt_dir), resume=True, write_agent_state=True
            )
        ),
        out_dir=out_2,
    )
    assert res2.checkpoint_receipt is not None
    assert res2.checkpoint_receipt["resumed"] is True

    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        [
            "optimize",
            "anything",
            "--evaluator-module",
            str(mod_path),
            "--out",
            str(tmp_path / "oa_cli"),
            "--engine",
            "best_of_n",
            "--objective",
            "Sample candidates",
            "--reflection-provider",
            "stub",
            "--max-evals",
            "4",
            "--max-n",
            "2",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    parsed = json.loads(cli_res.stdout.strip())
    assert parsed["engine"] == "best_of_n"
    assert parsed["best_score"] == 0.6

    # Reject untrusted evaluator module outside DSPX_TRUSTED_PROGRAM_ROOTS.
    monkeypatch.delenv("DSPX_TRUSTED_PROGRAM_ROOTS", raising=False)
    with pytest.raises(ValueError, match="trusted root"):
        run_optimize_anything_from_module(
            evaluator_module=mod_path,
            objective="Fail untrusted",
            engine="gepa",
            max_evals=2,
        )
