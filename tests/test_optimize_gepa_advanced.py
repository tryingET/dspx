# summary: "Offline unit, integration, and adversarial security tests for GEPA main search capabilities."
# read_when:
#   - "Changing GEPA merge, frontier, stoppers, ComBEE reflection, enrichers, checkpoints, or warm-start."

from __future__ import annotations

import csv
import io
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dspy.lm15 import TransportError as LMTransportError
from typer.testing import CliRunner

from dspx.cli.dspx import app
from dspx.services.gepa_checkpoint_custody import (
    DSPX_CHECKPOINT_RECEIPT_FILENAME,
    DSPX_GEPA_STATE_BIN,
    DSPxReflectionCallable,
    ScoreSummaryEnricher,
    verify_gepa_checkpoint_receipt,
)
from dspx.services.gepa_proposal_policy import (
    GEPAProposalConfig,
    GEPAReceiptCallback,
    TerminalGEPAReflectionLM,
    compile_with_terminal_reflection_effects,
)
from dspx.services.gepa_search_policy import (
    GEPACheckpointConfig,
    GEPAFrontierConfig,
    GEPAMergeConfig,
    GEPAReflectionConfig,
    GEPASearchConfig,
    GEPAStopperConfig,
)
from dspx.services.optimize_service import (
    load_gepa_program,
    run_gepa_optimize,
)


def _write_program_and_data(
    tmp_path: Path,
    *,
    with_enricher_hook: bool = False,
    hook_marker: Path | None = None,
) -> tuple[Path, Path, Path]:
    lines = [
        "import dspy",
        "from pathlib import Path",
        "",
        "class Student(dspy.Module):",
        "    def __init__(self):",
        "        super().__init__()",
        "        self.predict = dspy.Predict('question -> answer')",
        "",
        "    def forward(self, question: str) -> dspy.Prediction:",
        "        return self.predict(question=question)",
        "",
        "def build_student() -> dspy.Module:",
        "    return Student()",
    ]
    if with_enricher_hook and hook_marker is not None:
        lines.extend(
            [
                "",
                "def enrich_reflective_dataset(*, candidate, eval_batch, components_to_update, reflective_dataset):",
                f"    Path({str(hook_marker)!r}).write_text('called', encoding='utf-8')",
                "    out = {}",
                "    for comp, rows in reflective_dataset.items():",
                "        out[comp] = [{**dict(row), 'program_hook_tag': 'verified'} for row in rows]",
                "    return out",
            ]
        )
    program = tmp_path / "prog.py"
    program.write_text("\n".join(lines) + "\n", encoding="utf-8")

    train = tmp_path / "train.csv"
    with train.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["question", "answer"])
        w.writeheader()
        for idx in range(6):
            w.writerow({"question": f"What is {idx}+{idx}?", "answer": str(idx * 2)})

    val = tmp_path / "val.csv"
    with val.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["question", "answer"])
        w.writeheader()
        w.writerow({"question": "What is 7+7?", "answer": "14"})
        w.writerow({"question": "What is 8+8?", "answer": "16"})

    return program, train, val


def test_search_config_validation_and_roundtrip() -> None:
    cfg = GEPASearchConfig(
        merge=GEPAMergeConfig(
            use_merge=True, max_merge_invocations=4, merge_val_overlap_floor=2
        ),
        frontier=GEPAFrontierConfig(
            frontier_type="hybrid",
            candidate_selection_strategy="top_k_pareto",
            val_evaluation_policy="full_eval",
            cache_evaluation=True,
        ),
        stoppers=GEPAStopperConfig(
            no_improvement_patience=3,
            score_threshold=0.95,
            timeout_seconds=120.0,
            max_tracked_candidates=16,
            max_candidate_proposals=8,
        ),
        reflection=GEPAReflectionConfig(
            mode="combee",
            reflection_minibatch_size=4,
            skip_perfect_score=False,
            component_selector="all",
            combee_duplication_factor=3,
            combee_batch_reflection=False,
            combee_aggregation_prompt_template="Combine <curr_param> with <side_info>",
            reflection_prompt_template="Revise <curr_param> given <side_info>",
            dataset_enricher="score-summary",
        ),
        checkpoint=GEPACheckpointConfig(
            run_dir="/tmp/gepa-ckpt",
            resume=False,
            write_agent_state=True,
        ),
    )
    assert GEPASearchConfig.from_dict(cfg.to_dict()) == cfg
    manifest = cfg.to_manifest()
    assert manifest["schema_version"] == "dspx-gepa-search-config-v1"
    assert manifest["stoppers"]["active_stopper_types"] == [  # type: ignore[index]
        "NoImprovementStopper",
        "ScoreThresholdStopper",
        "TimeoutStopCondition",
        "MaxTrackedCandidatesStopper",
        "MaxCandidateProposalsStopper",
    ]
    # Custom templates are flagged by booleans, not echoed verbatim in receipts.
    assert manifest["reflection"]["has_custom_reflection_prompt_template"] is True  # type: ignore[index]
    assert manifest["reflection"]["reflection_prompt_template"] is None  # type: ignore[index]


@pytest.mark.parametrize(
    "factory",
    [
        lambda: GEPAMergeConfig(use_merge=True, max_merge_invocations=0),
        lambda: GEPAMergeConfig(max_merge_invocations=65),
        lambda: GEPAMergeConfig(merge_val_overlap_floor=0),
        lambda: GEPAFrontierConfig(frontier_type="invalid"),  # type: ignore[arg-type]
        lambda: GEPAFrontierConfig(candidate_selection_strategy="random"),  # type: ignore[arg-type]
        lambda: GEPAFrontierConfig(cache_evaluation="yes"),  # type: ignore[arg-type]
        lambda: GEPAStopperConfig(no_improvement_patience=0),
        lambda: GEPAStopperConfig(score_threshold=float("nan")),
        lambda: GEPAStopperConfig(timeout_seconds=0.0),
        lambda: GEPAStopperConfig(timeout_seconds=100_000.0),
        lambda: GEPAReflectionConfig(mode="default", combee_duplication_factor=3),
        lambda: GEPAReflectionConfig(mode="default", combee_batch_reflection=False),
        lambda: GEPAReflectionConfig(
            mode="combee",
            combee_aggregation_prompt_template="missing placeholders",
        ),
        lambda: GEPAReflectionConfig(reflection_prompt_template="only <curr_param>"),
        lambda: GEPACheckpointConfig(resume=True),
        lambda: GEPACheckpointConfig(write_agent_state=True),
        lambda: GEPACheckpointConfig(
            run_dir="/tmp/a", resume=True, resume_from_state="/tmp/b"
        ),
    ],
)
def test_search_config_rejects_invalid_or_unbounded_settings(factory: Any) -> None:
    with pytest.raises(ValueError):
        factory()


def test_score_summary_enricher_and_receipt_callback_counters() -> None:
    enricher = ScoreSummaryEnricher()
    original_row = {"Inputs": {"question": "q1"}, "Feedback": "ok"}
    dataset = {"predict": [original_row, {"Inputs": {"question": "q2"}}]}
    eval_batch = SimpleNamespace(scores=[0.25, 0.75])

    enriched = enricher(
        candidate={"predict": "inst"},
        eval_batch=eval_batch,
        components_to_update=["predict"],
        reflective_dataset=dataset,
    )
    assert "dspx_batch_stats" not in original_row
    assert enriched["predict"][0]["dspx_batch_stats"] == {
        "batch_size": 2,
        "batch_mean_score": 0.5,
        "batch_min_score": 0.25,
        "batch_max_score": 0.75,
        "example_score": 0.25,
        "example_rank": 2,
    }
    assert enriched["predict"][1]["dspx_batch_stats"]["example_rank"] == 1

    cb = GEPAReceiptCallback()
    cb.on_merge_attempted({})
    cb.on_merge_accepted({})
    cb.on_merge_rejected({})
    cb.on_pareto_front_updated({})
    cb.on_state_saved({})
    cb.on_evaluation_skipped({})
    cb.on_proposal_end({"metadata": {"combee:num_groups": 2}})
    counts = cb.to_manifest()
    assert counts["merge_attempts"] == 1
    assert counts["merge_accepted"] == 1
    assert counts["merge_rejected"] == 1
    assert counts["pareto_front_updates"] == 1
    assert counts["state_saves"] == 1
    assert counts["evaluation_skips"] == 1
    assert counts["combee_proposals"] == 1
    assert counts["event_payloads_retained"] is False


def test_combee_reflection_preserves_terminal_provider_abort() -> None:
    from gepa.proposer.reflective_mutation.combee import ComBEEReflectionLM

    class FailingLM:
        def __call__(self, prompt: str) -> list[str]:
            del prompt
            raise LMTransportError(
                "indeterminate",
                code="effect_indeterminate",
                provider="StubProvider",
            )

    combee = ComBEEReflectionLM(
        lm=DSPxReflectionCallable(TerminalGEPAReflectionLM(FailingLM())),
        duplication_factor=2,
    )

    class FakeGEPA:
        def compile(self, **kwargs: object) -> object:
            del kwargs
            try:
                combee.reflect(
                    {"predict": "initial"},
                    {"predict": [{"Inputs": {"q": "1"}, "Feedback": "wrong"}]},
                    ["predict"],
                )
            except Exception:
                return "swallowed"
            return "done"

    with pytest.raises(LMTransportError) as captured:
        compile_with_terminal_reflection_effects(FakeGEPA())
    assert captured.value.code == "effect_indeterminate"


def test_gepa_optimize_combee_merge_frontier_cache_stoppers_and_enricher_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    hook_marker = tmp_path / "hook_called.txt"
    program, train, val = _write_program_and_data(
        tmp_path, with_enricher_hook=True, hook_marker=hook_marker
    )
    out_dir = tmp_path / "out_combee"

    search_cfg = GEPASearchConfig(
        merge=GEPAMergeConfig(
            use_merge=True, max_merge_invocations=2, merge_val_overlap_floor=1
        ),
        frontier=GEPAFrontierConfig(
            frontier_type="instance",
            candidate_selection_strategy="top_k_pareto",
            cache_evaluation=True,
        ),
        stoppers=GEPAStopperConfig(
            no_improvement_patience=2,
            score_threshold=0.99,
            timeout_seconds=60.0,
            max_candidate_proposals=4,
        ),
        reflection=GEPAReflectionConfig(
            mode="combee",
            reflection_minibatch_size=4,
            skip_perfect_score=False,
            component_selector="all",
            combee_duplication_factor=2,
            combee_batch_reflection=True,
            dataset_enricher="program-hook",
        ),
    )
    result = run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out_dir,
        auto=None,
        max_metric_calls=12,
        seed=0,
        proposal_config=GEPAProposalConfig(),
        search_config=search_cfg,
    )

    assert hook_marker.is_file() and hook_marker.read_text(encoding="utf-8") == "called"
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["gepa"]["search_config"] == search_cfg.to_manifest()
    assert result.search_config == search_cfg.to_manifest()
    assert manifest["gepa"]["run_stats"]["event_counts"]["combee_proposals"] >= 1
    assert not list(out_dir.rglob("*.pkl"))
    assert not list(out_dir.rglob("*.bin"))
    loaded = load_gepa_program(out_dir)
    assert loaded is not None


def test_gepa_optimize_direct_python_enricher_hook_in_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    program, train, val = _write_program_and_data(tmp_path)
    out_dir = tmp_path / "out_direct_enricher"
    seen_components: list[list[str]] = []

    def custom_enricher(
        *,
        candidate: dict[str, str],
        eval_batch: Any,
        components_to_update: list[str],
        reflective_dataset: dict[str, list[dict[str, Any]]],
    ) -> dict[str, list[dict[str, Any]]]:
        del candidate, eval_batch
        seen_components.append(list(components_to_update))
        return {
            comp: [{**dict(r), "custom_enriched": True} for r in rows]
            for comp, rows in reflective_dataset.items()
        }

    before_threads = [t.ident for t in threading.enumerate()]
    run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out_dir,
        auto=None,
        max_metric_calls=10,
        seed=0,
        search_config=GEPASearchConfig(
            reflection=GEPAReflectionConfig(skip_perfect_score=False)
        ),
        reflective_dataset_enricher=custom_enricher,
    )
    assert seen_components and all(seen_components)
    assert [t.ident for t in threading.enumerate()] == before_threads

    # Control: an unrelated pre-existing outer tqdm bar and monitor are preserved.
    from tqdm import tqdm

    prior_monitor = tqdm.monitor
    outer = tqdm(total=2, file=io.StringIO(), desc="outer bar")
    monitor = tqdm.monitor
    try:
        assert monitor is not None and monitor.is_alive()
        run_gepa_optimize(
            program_path=program,
            train_path=train,
            val_path=val,
            out_dir=tmp_path / "out_direct_enricher_outer_tqdm",
            auto=None,
            max_metric_calls=6,
            seed=0,
            search_config=GEPASearchConfig(
                reflection=GEPAReflectionConfig(skip_perfect_score=False)
            ),
            reflective_dataset_enricher=custom_enricher,
        )
        assert tqdm.monitor is monitor
        assert monitor.is_alive()
        assert outer in monitor.get_instances()
    finally:
        outer.close()
        if prior_monitor is None and monitor is not None and tqdm.monitor is monitor:
            monitor.exit()
            tqdm.monitor = None
    assert [t.ident for t in threading.enumerate()] == before_threads


def test_gepa_checkpoint_custody_resume_agent_state_and_fail_closed_tamper_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    program, train, val = _write_program_and_data(tmp_path)
    run_dir = tmp_path / "ckpt_run"
    out_dir_1 = tmp_path / "out_1"
    out_dir_2 = tmp_path / "out_2"

    # 1. Fresh run creates custody-receipted run_dir + agent state JSON tree while out_dir stays pure JSON.
    res1 = run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out_dir_1,
        auto=None,
        max_metric_calls=6,
        seed=0,
        search_config=GEPASearchConfig(
            reflection=GEPAReflectionConfig(
                skip_perfect_score=False, dataset_enricher="score-summary"
            ),
            checkpoint=GEPACheckpointConfig(
                run_dir=str(run_dir), resume=False, write_agent_state=True
            ),
        ),
    )
    assert (run_dir / DSPX_GEPA_STATE_BIN).is_file()
    receipt_path = run_dir / DSPX_CHECKPOINT_RECEIPT_FILENAME
    assert receipt_path.is_file()
    assert (receipt_path.stat().st_mode & 0o777) == 0o600
    assert (run_dir / "iterations" / "seed").is_dir()
    assert res1.checkpoint_receipt is not None
    assert res1.checkpoint_receipt["checkpoint_pickle_trusted_local_only"] is True
    assert not list(out_dir_1.rglob("*.bin"))
    assert not list(out_dir_1.rglob("*.pkl"))

    # 2. Implicit reload with resume=False MUST fail closed!
    with pytest.raises(ValueError, match="Refusing to implicitly load existing"):
        run_gepa_optimize(
            program_path=program,
            train_path=train,
            val_path=val,
            out_dir=tmp_path / "out_implicit_fail",
            auto=None,
            max_metric_calls=8,
            seed=0,
            search_config=GEPASearchConfig(
                checkpoint=GEPACheckpointConfig(run_dir=str(run_dir), resume=False)
            ),
        )

    # 3. Valid trusted-local resume succeeds and chains prior_receipt_sha256!
    res2 = run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out_dir_2,
        auto=None,
        max_metric_calls=12,
        seed=0,
        search_config=GEPASearchConfig(
            reflection=GEPAReflectionConfig(skip_perfect_score=False),
            checkpoint=GEPACheckpointConfig(
                run_dir=str(run_dir), resume=True, write_agent_state=True
            ),
        ),
    )
    assert res2.checkpoint_receipt is not None
    assert res2.checkpoint_receipt["resumed"] is True
    assert res2.checkpoint_receipt["prior_receipt_sha256"]

    # 4. Overlapping run_dir and out_dir MUST fail closed!
    with pytest.raises(ValueError, match="must not overlap out_dir"):
        run_gepa_optimize(
            program_path=program,
            train_path=train,
            out_dir=tmp_path / "out_overlap",
            auto=None,
            max_metric_calls=4,
            seed=0,
            search_config=GEPASearchConfig(
                checkpoint=GEPACheckpointConfig(
                    run_dir=str(tmp_path / "out_overlap" / "ckpt"), resume=False
                )
            ),
        )

    # 5. Symlink run_dir MUST fail closed!
    symlink_run = tmp_path / "ckpt_link"
    os.symlink(run_dir, symlink_run)
    with pytest.raises(ValueError, match="contains a symlink"):
        verify_gepa_checkpoint_receipt(symlink_run)

    # 6. Future unsupported schema version in receipt MUST fail closed!
    receipt_data = json.loads(receipt_path.read_text(encoding="utf-8"))
    future_dir = tmp_path / "ckpt_future"
    future_dir.mkdir()
    (future_dir / DSPX_GEPA_STATE_BIN).write_bytes(
        (run_dir / DSPX_GEPA_STATE_BIN).read_bytes()
    )
    future_receipt = {**receipt_data, "gepa_validation_schema_version": 999}
    (future_dir / DSPX_CHECKPOINT_RECEIPT_FILENAME).write_text(
        json.dumps(future_receipt), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unsupported"):
        verify_gepa_checkpoint_receipt(future_dir)

    # 7. Tampered gepa_state.bin MUST fail closed BEFORE pickle.load!
    tampered_dir = tmp_path / "ckpt_tampered"
    tampered_dir.mkdir()
    (tampered_dir / DSPX_GEPA_STATE_BIN).write_bytes(b"corrupted-pickle-bytes")
    (tampered_dir / DSPX_CHECKPOINT_RECEIPT_FILENAME).write_text(
        receipt_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="SHA-256 does not match"):
        run_gepa_optimize(
            program_path=program,
            train_path=train,
            val_path=val,
            out_dir=tmp_path / "out_tamper",
            auto=None,
            max_metric_calls=8,
            seed=0,
            search_config=GEPASearchConfig(
                checkpoint=GEPACheckpointConfig(run_dir=str(tampered_dir), resume=True)
            ),
        )

    # 8. Unreceipted gepa_state.bin MUST fail closed!
    unreceipted_dir = tmp_path / "ckpt_unreceipted"
    unreceipted_dir.mkdir()
    (unreceipted_dir / DSPX_GEPA_STATE_BIN).write_bytes(b"untrusted")
    with pytest.raises(ValueError, match="without DSPx checkpoint receipt"):
        verify_gepa_checkpoint_receipt(unreceipted_dir)


def test_gepa_pickle_free_json_warm_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    program, train, val = _write_program_and_data(tmp_path)
    out_1 = tmp_path / "warm_1"
    out_2 = tmp_path / "warm_2"

    run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out_1,
        auto=None,
        max_metric_calls=4,
        seed=0,
    )
    run_gepa_optimize(
        program_path=program,
        train_path=train,
        val_path=val,
        out_dir=out_2,
        auto=None,
        max_metric_calls=4,
        seed=1,
        search_config=GEPASearchConfig(
            checkpoint=GEPACheckpointConfig(resume_from_state=str(out_1))
        ),
    )
    manifest = json.loads((out_2 / "manifest.json").read_text(encoding="utf-8"))
    warm = manifest["gepa"]["warm_start"]
    assert warm["schema_version"] == "dspx-gepa-warm-start-v1"
    assert warm["serialization"] == "json_only_no_pickle"
    assert warm["predictor_count"] == 1
    assert not list(out_2.rglob("*.bin"))
    assert not list(out_2.rglob("*.pkl"))


def test_optimize_gepa_cli_forwards_full_search_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import dspx.services.optimize_service as optimize_service

    captured: dict[str, Any] = {}

    class FakeResult:
        out_dir = tmp_path / "out_cli"

    def fake_run(**kwargs: Any) -> FakeResult:
        captured.update(kwargs)
        return FakeResult()

    monkeypatch.setattr(optimize_service, "run_gepa_optimize", fake_run)
    program, train, _ = _write_program_and_data(tmp_path)

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "optimize",
            "gepa",
            "--program",
            str(program),
            "--train",
            str(train),
            "--out",
            str(tmp_path / "out_cli"),
            "--student-provider",
            "stub",
            "--max-metric-calls",
            "10",
            "--no-merge",
            "--frontier-type",
            "cartesian",
            "--candidate-selection",
            "epsilon_greedy",
            "--cache-evaluation",
            "--no-improvement-patience",
            "3",
            "--score-threshold",
            "0.9",
            "--timeout-seconds",
            "45",
            "--reflection-mode",
            "combee",
            "--combee-duplication-factor",
            "3",
            "--dataset-enricher",
            "score-summary",
        ],
    )
    assert res.exit_code == 0, res.output
    cfg = captured["search_config"]
    assert isinstance(cfg, GEPASearchConfig)
    assert cfg.merge.use_merge is False
    assert cfg.merge.max_merge_invocations == 0
    assert cfg.frontier.frontier_type == "cartesian"
    assert cfg.frontier.candidate_selection_strategy == "epsilon_greedy"
    assert cfg.frontier.cache_evaluation is True
    assert cfg.stoppers.no_improvement_patience == 3
    assert cfg.stoppers.score_threshold == 0.9
    assert cfg.stoppers.timeout_seconds == 45.0
    assert cfg.reflection.mode == "combee"
    assert cfg.reflection.combee_duplication_factor == 3
    assert cfg.reflection.dataset_enricher == "score-summary"


def test_require_gepa_main_capability_fails_closed_when_main_symbols_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gepa

    import dspx.services.gepa_checkpoint_custody as custody

    # Locked workspace gepa@a1c0d033 passes every main-only capability check.
    for feature in (
        "combee",
        "stateless_reflection_lm",
        "reflective_dataset_enricher",
        "write_agent_state",
        "optimize_anything",
    ):
        custody.require_gepa_main_capability(feature)

    # Simulate standalone wheel installed against PyPI gepa==0.1.4 lacking main modules/kwargs.
    monkeypatch.setattr(custody, "installed_gepa_git_rev", lambda: None)

    def missing_import(name: str, *_args: Any, **_kwargs: Any) -> Any:
        raise ModuleNotFoundError(f"No module named {name!r}")

    monkeypatch.setattr(custody.importlib, "import_module", missing_import)

    def legacy_optimize(student: Any, trainset: Any) -> Any:
        return student, trainset

    monkeypatch.setattr(gepa, "optimize", legacy_optimize)

    for feature in (
        "combee",
        "stateless_reflection_lm",
        "reflective_dataset_enricher",
        "write_agent_state",
        "optimize_anything",
    ):
        with pytest.raises(RuntimeError) as exc_info:
            custody.require_gepa_main_capability(feature)
        msg = str(exc_info.value)
        assert custody.PINNED_GEPA_GIT_REV in msg
        assert "gepa>=0.1.4,<0.2.0" in msg
        assert "PyPI/unpinned" in msg

    # Base default GEPASearchConfig without main-only options still builds cleanly!
    base_direct, base_nested = GEPASearchConfig().build_dspy_gepa_options(
        terminal_reflection_lm=lambda _prompt: "ok"
    )
    assert base_direct["use_merge"] is True
    assert "reflective_dataset_enricher" not in base_nested
    assert "write_agent_state" not in base_nested

    # Requesting ComBEE against simulated PyPI 0.1.4 fails closed with actionable guidance.
    with pytest.raises(RuntimeError, match=custody.PINNED_GEPA_GIT_REV):
        GEPASearchConfig(
            reflection=GEPAReflectionConfig(mode="combee")
        ).build_dspy_gepa_options(terminal_reflection_lm=lambda _prompt: "ok")
