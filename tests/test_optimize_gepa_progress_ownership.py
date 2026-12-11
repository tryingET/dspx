# summary: "Offline ownership and lifecycle tests for process-isolated GEPA optimization."
# read_when:
#   - "Changing GEPA optimizer subprocess isolation, progress-monitor ownership, error propagation, or child reaping."

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import dspy
import pytest
from tqdm import tqdm

from dspx.dspy_typed_lm import DSPyTypedLMAdapter
from dspx.provider_registry import ProviderSelectionRequiredError
from dspx.services.gepa_proposal_policy import GEPAProposalConfig
from dspx.services.optimize_gepa_child import (
    CHILD_EXIT_ERROR,
    CHILD_RESULT_SCHEMA,
    run_gepa_optimize_child,
)
from dspx.services.optimize_service import run_gepa_optimize
from dspx.stub_provider import StubProvider


def _write_benign_stub_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    program = tmp_path / "prog.py"
    program.write_text(
        "\n".join(
            [
                "import dspy",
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
                "",
            ]
        ),
        encoding="utf-8",
    )
    train = tmp_path / "train.csv"
    with train.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["question", "answer"])
        writer.writeheader()
        writer.writerow({"question": "What is 2+2?", "answer": "4"})
        writer.writerow({"question": "What is 3+3?", "answer": "6"})
    return program, train, tmp_path / "optimized"


def _live_child_pids() -> bytes:
    with open(f"/proc/self/task/{os.getpid()}/children", "rb") as handle:
        return handle.read(4096).strip()


def test_gepa_optimize_isolated_compile_save_leaves_no_threads_or_children(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    prior_lm = DSPyTypedLMAdapter(StubProvider())
    original_lm = getattr(dspy.settings, "lm", None)
    dspy.configure(lm=prior_lm)
    before_threads = [t.ident for t in threading.enumerate()]

    program, train, out_dir = _write_benign_stub_fixture(tmp_path)
    try:
        result = run_gepa_optimize(
            program_path=program,
            train_path=train,
            out_dir=out_dir,
            auto=None,
            max_metric_calls=2,
            seed=0,
            proposal_config=GEPAProposalConfig(),
        )
    finally:
        after_lm = getattr(dspy.settings, "lm", None)
        dspy.configure(lm=original_lm)

    assert after_lm is prior_lm
    assert [t.ident for t in threading.enumerate()] == before_threads
    assert _live_child_pids() == b""
    assert result.out_dir == out_dir
    assert (out_dir / "manifest.json").is_file()
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["dspy_version"] == "3.5.0"
    assert manifest["gepa_version"] == "0.1.4"
    assert manifest["gepa"]["run_stats"]["candidate_count"] >= 1
    assert manifest["gepa"]["run_stats"]["total_metric_calls"] >= 1
    assert manifest["output_payload"]["files"]


def test_gepa_optimize_preserves_unrelated_outer_tqdm_bar_and_monitor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    program, train, out_dir = _write_benign_stub_fixture(tmp_path)
    before_threads = [t.ident for t in threading.enumerate()]
    prior_monitor = tqdm.monitor
    outer = tqdm(total=2, file=io.StringIO(), desc="unrelated outer bar")
    monitor = tqdm.monitor
    try:
        assert monitor is not None
        assert monitor.is_alive()
        assert outer in monitor.get_instances()
        result = run_gepa_optimize(
            program_path=program,
            train_path=train,
            out_dir=out_dir,
            auto=None,
            max_metric_calls=2,
            seed=0,
        )
        assert result.out_dir == out_dir
        assert tqdm.monitor is monitor
        assert monitor.is_alive()
        assert outer in monitor.get_instances()
        assert _live_child_pids() == b""
    finally:
        outer.close()
        if prior_monitor is None and monitor is not None and tqdm.monitor is monitor:
            monitor.exit()
            tqdm.monitor = None
    assert [t.ident for t in threading.enumerate()] == before_threads


def test_gepa_optimize_child_propagates_typed_errors_and_reaps_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DSPX_PROVIDER", raising=False)
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    program, train, out_dir = _write_benign_stub_fixture(tmp_path)
    before_threads = [t.ident for t in threading.enumerate()]

    with pytest.raises(ProviderSelectionRequiredError):
        run_gepa_optimize(
            program_path=program,
            train_path=train,
            out_dir=out_dir,
            auto=None,
            max_metric_calls=2,
            seed=0,
        )

    assert [t.ident for t in threading.enumerate()] == before_threads
    assert _live_child_pids() == b""


def test_gepa_optimize_child_preserves_lm_transport_error_identity() -> None:
    envelope = json.dumps(
        {
            "schema_version": CHILD_RESULT_SCHEMA,
            "kind": "error",
            "mlflow_fluent_warnings": [],
            "error": {
                "type": "LMTransportError",
                "message": "indeterminate",
                "code": "effect_indeterminate",
                "model": "stub/echo",
                "provider": "StubProvider",
            },
        }
    )
    script = (
        "import sys; "
        f"sys.stdout.write({envelope!r}); "
        "sys.stdout.flush(); "
        f"raise SystemExit({CHILD_EXIT_ERROR})"
    )

    with pytest.raises(dspy.lm15.TransportError) as captured:
        run_gepa_optimize_child(
            {"probe": True},
            argv=(sys.executable, "-B", "-c", script),
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            timeout=10.0,
        )

    assert captured.value.code == "effect_indeterminate"
    assert captured.value.provider == "StubProvider"
    assert _live_child_pids() == b""


def test_gepa_optimize_child_timeout_reaps_process_group() -> None:
    before_threads = [t.ident for t in threading.enumerate()]
    script = "import time; time.sleep(30)"

    with pytest.raises(subprocess.TimeoutExpired):
        run_gepa_optimize_child(
            {"probe": True},
            argv=(sys.executable, "-B", "-c", script),
            env={"PYTHONDONTWRITEBYTECODE": "1"},
            timeout=0.15,
        )

    assert [t.ident for t in threading.enumerate()] == before_threads
    assert _live_child_pids() == b""
