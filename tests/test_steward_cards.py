# summary: "Tests bounded DSPx steward decision-card/1 generation and descriptive calibration CLIs."
# read_when:
#   - "Changing dspx.steward_cards or dspx.steward_calibration."

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

import pytest

import dspx.steward_calibration as steward_calibration
import dspx.steward_cards as steward_cards

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_imports_resolve_inside_candidate_worktree() -> None:
    cards_path = Path(steward_cards.__file__).resolve()
    cal_path = Path(steward_calibration.__file__).resolve()
    assert REPO_ROOT in cards_path.parents
    assert REPO_ROOT in cal_path.parents


def test_recorded_fixture_vector_and_compass_cards() -> None:
    for framework in ("vector", "compass"):
        req = {
            "target_id": "decision:187",
            "framework": framework,
            "title": "Adopt bounded pilot",
            "repo": "agent-kernel",
        }
        card = steward_cards.generate_card_from_request(req, mode="fixture")
        assert card["schema"] == "decision-card/1"
        assert card["target_id"] == "decision:187"
        assert card["generated_by"] == framework
        assert card["recommended"] in {o["id"] for o in card["options"]}
        assert card["reversal_condition"]
        assert card["provenance"]["mode"] == "recorded_fixture"
        assert card["provenance"]["is_live_prediction"] is False
        if framework == "compass":
            assert len(card["falsifying_checks"]) >= 1


def test_stub_mode_refuses_to_masquerade_as_live_prediction() -> None:
    req = {"target_id": "task:8119", "framework": "vector", "title": "Test"}
    with pytest.raises(ValueError, match="stub_non_predictive_refused"):
        steward_cards.generate_card_from_request(req, mode="stub")


def test_loopback_provider_rejects_non_loopback_and_cloud_urls() -> None:
    req = {"target_id": "decision:187", "framework": "vector"}
    for bad_url in (
        "https://api.openai.com/v1/chat/completions",
        "http://example.com:8080/generate",
        "http://192.168.1.50:9000/generate",
        "https://127.0.0.1:8080/generate",
        "http://user:pass@127.0.0.1:8080/generate",
    ):
        with pytest.raises(ValueError):
            steward_cards.generate_card_from_request(
                req, mode="loopback", provider_url=bad_url
            )


def test_loopback_provider_accepts_valid_local_server_and_validates_schema() -> None:
    expected_card = steward_cards.build_recorded_fixture_card(
        {
            "target_id": "decision:42",
            "framework": "compass",
            "title": "Local loopback test",
            "repo": "dspx",
        }
    )
    expected_card.pop("provenance", None)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps(expected_card).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        card = steward_cards.generate_card_from_request(
            {"target_id": "decision:42", "framework": "compass"},
            mode="loopback",
            provider_url=f"http://127.0.0.1:{port}/generate",
        )
        assert card["target_id"] == "decision:42"
        assert card["generated_by"] == "compass"
        assert card["provenance"]["mode"] == "loopback_provider"
        assert card["provenance"]["is_live_prediction"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_cli_stdin_stdout_bounds_and_modes() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "dspx-core" / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "dspx.steward_cards", "--mode", "fixture"],
        input=json.dumps(
            {
                "target_id": "thread:t-abc123",
                "framework": "vector",
                "title": "Need confirm",
            }
        ),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    card = json.loads(proc.stdout)
    assert card["target_id"] == "thread:t-abc123"
    assert card["generated_by"] == "vector"

    # Oversized stdin must fail closed
    big = json.dumps(
        {"target_id": "task:1", "framework": "vector", "title": "x" * 70_000}
    )
    proc_big = subprocess.run(
        [sys.executable, "-m", "dspx.steward_cards", "--mode", "fixture"],
        input=big,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_big.returncode == 2
    assert "exceeds" in proc_big.stderr

    # Stub mode fails closed with explicit non-predictive notice
    proc_stub = subprocess.run(
        [sys.executable, "-m", "dspx.steward_cards", "--mode", "stub"],
        input=json.dumps({"target_id": "task:1", "framework": "vector"}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc_stub.returncode == 2
    err_payload = json.loads(proc_stub.stderr)
    assert err_payload["is_live_prediction"] is False


def test_descriptive_calibration_joins_typed_targets_and_explicit_denominators() -> (
    None
):
    c_dec = steward_cards.build_recorded_fixture_card(
        {"target_id": "decision:187", "framework": "vector", "title": "Decision 187"}
    )
    c_task = steward_cards.build_recorded_fixture_card(
        {"target_id": "task:8119", "framework": "compass", "title": "Task 8119"}
    )
    d_dec = steward_cards.compute_card_digest(c_dec)
    d_task = steward_cards.compute_card_digest(c_task)

    picks = [
        # Followed recommendation (B) on typed decision:* (no task_id!) -> succeeded
        {
            "target_id": "decision:187",
            "decision_pick": "option:B",
            "card_digest": d_dec,
        },
        # Overrode recommendation (picked A) on task:8119 -> regressed
        {
            "target_id": "task:8119",
            "task_id": 8119,
            "decision_pick": "option:A",
            "card_digest": d_task,
        },
        # Missing card digest -> excluded
        {"target_id": "decision:999", "decision_pick": "approve"},
        # Digest mismatch against wrong target -> excluded
        {
            "target_id": "decision:999",
            "decision_pick": "option:B",
            "card_digest": d_dec,
        },
        # Outcome pending/unknown -> unknown_outcome_unresolved
        {
            "target_id": "thread:t-1",
            "decision_pick": "option:B",
            "card_digest": steward_cards.compute_card_digest(
                steward_cards.build_recorded_fixture_card(
                    {"target_id": "thread:t-1", "framework": "vector"}
                )
            ),
        },
    ]
    c_thread = steward_cards.build_recorded_fixture_card(
        {"target_id": "thread:t-1", "framework": "vector"}
    )
    outcomes = [
        {
            "target_id": "decision:187",
            "card_digest": d_dec,
            "outcome": "succeeded",
            "receipt_ref": "ak-ev-1",
        },
        {
            "target_id": "task:8119",
            "card_digest": d_task,
            "outcome": "regressed",
            "receipt_ref": "ak-ev-2",
        },
        {"target_id": "thread:t-1", "outcome": "unknown", "receipt_ref": "ak-ev-3"},
        {"target_id": "bad:1", "outcome": "not_a_valid_outcome"},
    ]

    scorecard = steward_calibration.calibrate_picks(
        picks=picks,
        cards=[c_dec, c_task, c_thread],
        outcomes=outcomes,
    )
    assert scorecard["schema"] == "steward.calibration-scorecard/1"
    assert scorecard["analysis_type"] == "descriptive_only_not_causal"
    assert scorecard["causal_claim_permitted"] is False
    assert "descriptive" in scorecard["disclaimer"].lower()

    den = scorecard["denominators"]
    assert den["total_picks"] == 5
    assert den["evaluable_count"] == 2
    assert den["excluded_missing_card_digest"] == 1
    assert den["excluded_digest_target_mismatch"] == 1
    assert den["unknown_outcome_unresolved"] == 1
    assert den["invalid_outcome_receipts_ignored"] == 1

    assert scorecard["overall"]["followed_recommendation_count"] == 1
    assert scorecard["overall"]["followed_succeeded_rate"] == 1.0
    assert scorecard["overall"]["overrode_recommendation_count"] == 1
    assert scorecard["overall"]["overrode_succeeded_rate"] == 0.0
    assert "vector" in scorecard["by_framework"]
    assert "compass" in scorecard["by_framework"]


def test_calibration_cli_stdin_invocation() -> None:
    c_dec = steward_cards.build_recorded_fixture_card(
        {"target_id": "decision:187", "framework": "vector", "title": "Decision 187"}
    )
    d_dec = steward_cards.compute_card_digest(c_dec)
    payload = {
        "picks": [
            {
                "target_id": "decision:187",
                "decision_pick": "option:B",
                "card_digest": d_dec,
            }
        ],
        "cards": [c_dec],
        "outcomes": [
            {"target_id": "decision:187", "card_digest": d_dec, "outcome": "succeeded"}
        ],
    }
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "dspx-core" / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "dspx.steward_calibration"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["denominators"]["evaluable_count"] == 1
    assert out["causal_claim_permitted"] is False
