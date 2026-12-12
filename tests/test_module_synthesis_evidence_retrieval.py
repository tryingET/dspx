# summary: "Tests receipt and Oracle evidence retrieval for module synthesis diagnostics."
# read_when:
#   - "Changing module evidence matching, receipt validation, replay, or Oracle lookup."

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dspx.dtos import ModuleSpec
from dspx.services.module_synthesis_evidence import (
    build_module_synthesis_candidate_prior_readiness_advisory,
    build_module_synthesis_history_advisory,
    retrieve_module_synthesis_evidence,
)
from module_synthesis_evidence_helpers import (
    _generate_module_receipt,
    _generate_signature_receipt,
    _index_receipt,
)


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_collects_exact_match_receipts_and_oracle_neighbors(
    tmp_path: Path, monkeypatch
) -> None:
    exact_ok = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="exact-ok.py",
    )
    exact_drift = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="exact-drift.py",
    )
    non_match = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="other.py",
        name="Classifier",
        description="Classifies text",
        outputs=("label",),
    )
    signature_meta = _generate_signature_receipt(
        tmp_path,
        monkeypatch,
        output_name="sig.py",
    )

    (tmp_path / "exact-drift.py").write_text(
        "print('drifted output')\n", encoding="utf-8"
    )

    index_path = tmp_path / "oracle" / "coordinates.db"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    for meta_path in (exact_ok, exact_drift, non_match, signature_meta):
        _index_receipt(meta_path, index_path=index_path)

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=index_path,
        oracle_top_k=10,
    )

    assert bundle.request.to_dict() == {
        "name": "Summarizer",
        "description": "Summarizes text",
        "inputs": ["text"],
        "outputs": ["summary"],
        "use_signature": False,
        "template_version": "simple-v1",
    }
    assert bundle.retrieval_order == (
        "exact_match_receipts",
        "replay_verification",
        "oracle_neighbors",
    )
    assert bundle.receipts_scanned == 4
    assert bundle.oracle_index_available is True
    assert bundle.oracle_query_text == (
        "name: Summarizer\n"
        "description: Summarizes text\n"
        "inputs: ['text']\n"
        "outputs: ['summary']"
    )

    matches = bundle.exact_match_receipts
    assert len(matches) == 2
    assert bundle.positive_evidence_count == 1

    receipt_paths = {Path(item.receipt.receipt_path).name for item in matches}
    assert receipt_paths == {"exact-ok.py.meta.json", "exact-drift.py.meta.json"}

    healthy_by_receipt = {
        Path(item.receipt.receipt_path).name: item.positive_evidence for item in matches
    }
    assert healthy_by_receipt["exact-ok.py.meta.json"] is True
    assert healthy_by_receipt["exact-drift.py.meta.json"] is False

    drift_match = next(
        item
        for item in matches
        if Path(item.receipt.receipt_path).name == "exact-drift.py.meta.json"
    )
    assert drift_match.replay.replay_status == "failed"
    assert "output_hash_mismatch" in drift_match.replay.replay_error_codes
    assert drift_match.replay.local_facts["failed_replay_checks"] == [
        "output_hash_match"
    ]
    assert drift_match.receipt.selected_candidate_rank == 1
    assert drift_match.receipt.ranking_policy_id == "module.v7.multi-candidate-ranked"
    assert drift_match.receipt.synthesis is not None
    assert drift_match.receipt.synthesis_selection_policy is not None
    assert drift_match.receipt.synthesis_ranked_candidates
    assert drift_match.receipt.historical_diagnostics is not None
    assert drift_match.receipt.historical_diagnostics.candidate_prior_audit is not None
    assert (
        drift_match.receipt.historical_diagnostics.candidate_prior_divergence_explanation
        is not None
    )
    assert (
        drift_match.receipt.historical_diagnostics.candidate_prior_readiness_advisory
        is not None
    )
    assert (
        drift_match.receipt.historical_diagnostics.candidate_prior_counterfactual_advisory
        is not None
    )
    assert (
        drift_match.receipt.historical_diagnostics.shadow_predictive_ranking_advisory
        is not None
    )

    assert bundle.oracle_neighbors
    assert all(item.run_kind == "module-gen" for item in bundle.oracle_neighbors)
    assert all(item.receipt_identity for item in bundle.oracle_neighbors)

    payload = bundle.to_dict()
    assert payload["positive_evidence_count"] == 1
    assert len(payload["exact_match_receipts"]) == 2
    assert (
        payload["exact_match_receipts"][0]["receipt"]["replay_inputs"]["name"]
        == "Summarizer"
    )
    assert (
        payload["exact_match_receipts"][0]["receipt"]["synthesis_diagnostics"][
            "candidate_prior_audit"
        ]
        is not None
    )
    assert (
        payload["exact_match_receipts"][0]["receipt"]["synthesis_diagnostics"][
            "candidate_prior_counterfactual_advisory"
        ]
        is not None
    )
    assert (
        payload["exact_match_receipts"][0]["receipt"]["synthesis_diagnostics"][
            "shadow_predictive_ranking_advisory"
        ]
        is not None
    )
    assert all(item["run_kind"] == "module-gen" for item in payload["oracle_neighbors"])


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_exposes_missing_historical_diagnostics_to_readiness_rollup(
    tmp_path: Path, monkeypatch
) -> None:
    meta_path = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="single.py",
    )
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload.pop("synthesis_diagnostics", None)
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    readiness = build_module_synthesis_candidate_prior_readiness_advisory(bundle)

    assert len(bundle.exact_match_receipts) == 1
    assert bundle.exact_match_receipts[0].receipt.historical_diagnostics is None
    assert readiness["status"] == "candidate_prior_readiness_unavailable"
    assert readiness["history_summary"]["unusable_receipt_count"] == 1


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_rejects_malformed_shadow_surface(
    tmp_path: Path, monkeypatch
) -> None:
    meta_path = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="single.py",
    )
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    diagnostics = dict(payload.get("synthesis_diagnostics") or {})
    diagnostics["shadow_predictive_ranking_advisory"] = {
        "shadow_predictive_ranking_advisory_version": "v1"
    }
    payload["synthesis_diagnostics"] = diagnostics
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    assert bundle.exact_match_receipts == ()
    assert bundle.receipt_scan_error_count == 1
    assert bundle.receipt_scan_errors[0]["code"] == "receipt_invalid_sg2_surface"
    assert (
        bundle.receipt_scan_errors[0]["surface"] == "shadow_predictive_ranking_advisory"
    )


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_rejects_malformed_governed_policy_receipts(
    tmp_path: Path, monkeypatch
) -> None:
    meta_path = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="single.py",
    )
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    diagnostics = dict(payload.get("synthesis_diagnostics") or {})
    diagnostics["governed_policy_evaluations"] = [
        {"variant_class": "ranking_evaluation"}
    ]
    payload["synthesis_diagnostics"] = diagnostics
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    assert bundle.exact_match_receipts == ()
    assert bundle.receipt_scan_error_count == 1
    assert (
        bundle.receipt_scan_errors[0]["code"]
        == "receipt_invalid_governed_policy_evaluations"
    )
    assert bundle.receipt_scan_errors[0]["surface"] == "governed_policy_evaluations"


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_rejects_wrongly_typed_governed_policy_fields(
    tmp_path: Path, monkeypatch
) -> None:
    meta_path = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="single.py",
    )
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    diagnostics = dict(payload.get("synthesis_diagnostics") or {})
    diagnostics["governed_policy_evaluations"] = [
        {
            "policy_evaluation_receipt_version": False,
            "evaluation_contract_version": "v1",
            "variant_class": "ranking_evaluation",
            "variant_policy_id": "policy-id",
            "variant_policy_version": "v1",
            "variant_policy_mode": "governance_only",
            "outcome": "match",
            "authority_limit": "governance_only",
            "decision_rule_summary": "summary",
            "live_policy_context": {},
            "request_context": {},
            "bounded_inputs": {},
            "evaluation_result": {},
            "promotion_authority": {},
        }
    ]
    payload["synthesis_diagnostics"] = diagnostics
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    assert bundle.exact_match_receipts == ()
    assert bundle.receipt_scan_error_count == 1
    assert (
        bundle.receipt_scan_errors[0]["code"]
        == "receipt_invalid_governed_policy_evaluations"
    )
    assert bundle.receipt_scan_errors[0]["field"] == "policy_evaluation_receipt_version"


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_rejects_wrongly_typed_run_summary_fields(
    tmp_path: Path, monkeypatch
) -> None:
    meta_path = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="single.py",
    )
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    run_summary = dict(payload.get("run_summary") or {})
    run_summary["selected_candidate_rank"] = True
    payload["run_summary"] = run_summary
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    assert bundle.exact_match_receipts == ()
    assert bundle.receipt_scan_error_count == 1
    assert (
        bundle.receipt_scan_errors[0]["code"]
        == "receipt_invalid_selected_candidate_rank"
    )


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_handles_missing_oracle_index(
    tmp_path: Path, monkeypatch
) -> None:
    _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="single.py",
    )

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=tmp_path / "missing" / "coordinates.db",
    )

    assert len(bundle.exact_match_receipts) == 1
    assert bundle.oracle_index_available is False
    assert bundle.oracle_neighbors == ()
    assert bundle.positive_evidence_count == 1


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_respects_use_signature_in_exact_match(
    tmp_path: Path, monkeypatch
) -> None:
    plain = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="plain.py",
        use_signature=False,
    )
    signed = _generate_module_receipt(
        tmp_path,
        monkeypatch,
        output_name="signed.py",
        use_signature=True,
    )

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    plain_bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )
    signed_bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=True,
        receipts_path=tmp_path,
    )

    assert len(plain_bundle.exact_match_receipts) == 1
    assert Path(plain_bundle.exact_match_receipts[0].receipt.receipt_path) == plain
    assert len(signed_bundle.exact_match_receipts) == 1
    assert Path(signed_bundle.exact_match_receipts[0].receipt.receipt_path) == signed

    signed_receipt = json.loads(signed.read_text(encoding="utf-8"))
    assert signed_receipt["replay_inputs"]["use_signature"] is True


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_skips_malformed_exact_match_receipt_and_records_error(
    tmp_path: Path, monkeypatch
) -> None:
    malformed = tmp_path / "malformed.meta.json"
    malformed.write_text(
        json.dumps(
            {
                "receipt_version": "v2",
                "created_at": "2026-03-24T00:00:00+00:00",
                "run_kind": "module-gen",
                "provider": "stub",
                "output_path": str(tmp_path / "bad.py"),
                "hash": "abc",
                "template_version": "simple-v1",
                "cache_key": "cache-key",
                "cache_file": str(tmp_path / "cache" / "module" / "cache-key.json"),
                "cache_enabled": True,
                "replay_inputs": {
                    "name": "Summarizer",
                    "description": "Summarizes text",
                    "inputs": ["text"],
                    "outputs": ["summary"],
                    "use_signature": False,
                    "template_version": "simple-v1",
                },
                "run_summary": {
                    "backend": "synthesis_runtime",
                    "selected_candidate_id": "cand-a",
                    "selected_candidate_rank": "not-an-int",
                    "ranked_candidate_ids": ["cand-a"],
                    "ranking_policy_id": "module.v7.multi-candidate-ranked",
                },
            }
        ),
        encoding="utf-8",
    )

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    assert bundle.exact_match_receipts == ()
    assert bundle.receipt_scan_error_count == 1
    assert bundle.exact_match_receipt_scan_error_count == 1
    assert bundle.receipt_scan_errors[0]["receipt_path"] == str(malformed)
    assert (
        bundle.receipt_scan_errors[0]["code"]
        == "receipt_invalid_selected_candidate_rank"
    )
    advisory = build_module_synthesis_history_advisory(
        bundle,
        selected_candidate_id="cand-now",
        output_hash="hash-now",
        cache_key="cache-now",
    )
    assert advisory["status"] == "degraded_history_only"


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_records_invalid_json_receipts_as_scan_errors(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "malformed.meta.json"
    malformed.write_text("{not json", encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
    )

    assert bundle.exact_match_receipts == ()
    assert bundle.receipt_scan_error_count == 1
    assert bundle.exact_match_receipt_scan_error_count == 0
    assert bundle.receipt_scan_errors[0]["receipt_path"] == str(malformed)
    assert bundle.receipt_scan_errors[0]["code"] == "receipt_invalid_json"
    advisory = build_module_synthesis_history_advisory(
        bundle,
        selected_candidate_id="cand-now",
        output_hash="hash-now",
        cache_key="cache-now",
    )
    assert advisory["status"] == "no_history"
    assert (
        "ignored malformed non-attributable receipt scan errors outside exact-match authority"
        in advisory["notes"]
    )


@pytest.mark.slow
def test_retrieve_module_synthesis_evidence_reports_unavailable_oracle_lookup(
    tmp_path: Path,
) -> None:
    bad_db = tmp_path / "oracle" / "coordinates.db"
    bad_db.parent.mkdir(parents=True, exist_ok=True)
    bad_db.write_text("not sqlite", encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=bad_db,
    )

    assert bundle.oracle_lookup_status == "unavailable"
    assert bundle.oracle_index_available is False
    assert bundle.oracle_lookup_error is not None
    assert bundle.oracle_lookup_error["type"]


def test_retrieve_module_synthesis_evidence_skips_oversized_receipts_before_read(
    tmp_path: Path,
) -> None:
    oversized = tmp_path / "huge.py.meta.json"
    oversized.write_text('{"blob": "' + ("x" * 2048) + '"}', encoding="utf-8")
    small = tmp_path / "small.py.meta.json"
    small.write_text('{"kind": "signature"}', encoding="utf-8")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=tmp_path / "missing.db",
        max_receipt_bytes=512,
    )

    assert bundle.receipts_scanned == 2
    assert any(
        err["code"] == "receipt_too_large"
        and err["stage"] == "stat"
        and err["receipt_path"] == str(oversized)
        for err in bundle.receipt_scan_errors
    )


def test_retrieve_module_synthesis_evidence_caps_receipt_count_newest_first(
    tmp_path: Path,
) -> None:
    import os

    paths = []
    for idx in range(5):
        meta = tmp_path / f"r{idx}.py.meta.json"
        meta.write_text(f'{{"idx": {idx}}}', encoding="utf-8")
        ts = 1_700_000_000 + idx * 10
        os.utime(meta, (ts, ts))
        paths.append(meta)

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=tmp_path / "missing.db",
        max_receipts=2,
    )

    assert bundle.receipts_scanned == 2
    assert bundle.receipt_scan_error_count == 0


def test_retrieve_module_synthesis_evidence_enforces_total_byte_budget_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for idx in range(4):
        meta = tmp_path / f"chunk{idx}.py.meta.json"
        meta.write_text('{"pad": "' + ("a" * 300) + '"}', encoding="utf-8")

    monkeypatch.setenv("DSPX_MODULE_SYNTHESIS_EVIDENCE_MAX_RECEIPTS", "10")
    monkeypatch.setenv("DSPX_MODULE_SYNTHESIS_EVIDENCE_MAX_RECEIPT_BYTES", "1024")
    monkeypatch.setenv("DSPX_MODULE_SYNTHESIS_EVIDENCE_MAX_TOTAL_BYTES", "500")

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=tmp_path / "missing.db",
    )

    assert bundle.receipts_scanned == 1
    assert any(
        err["code"] == "receipt_scan_budget_exceeded" and err["stage"] == "scan_budget"
        for err in bundle.receipt_scan_errors
    )


def test_retrieve_module_synthesis_evidence_hard_byte_budget_utf8_and_top_k(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dspx.services.module_governance import module_synthesis_evidence_oracle_top_k

    # 1. oracle_top_k <= 0 clamps to 1; blank/invalid defaults to 5.
    for raw, expected in (("0", 1), ("-3", 1), ("", 5), ("bad", 5), ("9", 9)):
        monkeypatch.setenv("DSPX_MODULE_SYNTHESIS_EVIDENCE_ORACLE_TOP_K", raw)
        assert module_synthesis_evidence_oracle_top_k() == expected
    monkeypatch.delenv("DSPX_MODULE_SYNTHESIS_EVIDENCE_ORACLE_TOP_K", raising=False)

    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )

    # 2. Single 1000B file under max_total_bytes=1 must read 0 bytes.
    one_dir = tmp_path / "one"
    one_dir.mkdir()
    (one_dir / "a.py.meta.json").write_bytes(b"{" + b" " * 998 + b"}")
    b1 = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=one_dir,
        oracle_index_path=tmp_path / "missing.db",
        max_total_bytes=1,
    )
    assert b1.receipts_scanned == 0
    assert [e["code"] for e in b1.receipt_scan_errors] == [
        "receipt_scan_budget_exceeded"
    ]

    # 3. 3x300B invalid UTF-8 under max_total_bytes=500 charges 300B on decode failure
    #    and halts before reading the 2nd file.
    bad_dir = tmp_path / "bad_utf8"
    bad_dir.mkdir()
    for idx in range(3):
        (bad_dir / f"bad{idx}.py.meta.json").write_bytes(b"\xff" * 300)
    b2 = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=bad_dir,
        oracle_index_path=tmp_path / "missing.db",
        max_total_bytes=500,
    )
    assert b2.receipts_scanned == 1
    assert [e["code"] for e in b2.receipt_scan_errors] == [
        "receipt_read_failed",
        "receipt_scan_budget_exceeded",
    ]

    # 4. 3x1000B invalid UTF-8 under max_total_bytes=500 reads 0 bytes.
    big_bad = tmp_path / "big_bad_utf8"
    big_bad.mkdir()
    for idx in range(3):
        (big_bad / f"big{idx}.py.meta.json").write_bytes(b"\xff" * 1000)
    b3 = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=big_bad,
        oracle_index_path=tmp_path / "missing.db",
        max_total_bytes=500,
    )
    assert b3.receipts_scanned == 0
    assert [e["code"] for e in b3.receipt_scan_errors] == [
        "receipt_scan_budget_exceeded"
    ]


def test_load_bounded_receipt_concurrent_growth_never_exceeds_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from dspx.services import module_governance as mg

    # 1. Exact-at-cap (500B) valid JSON succeeds and charges exactly 500B.
    exact_path = tmp_path / "exact.py.meta.json"
    exact_payload = b'{"ok":true,' + b" " * (500 - 19) + b'"k":"v"}'
    assert len(exact_payload) == 500
    exact_path.write_bytes(exact_payload)
    loaded, err, charged = mg.load_bounded_receipt_for_evidence(
        exact_path, max_receipt_bytes=1024, remaining_total_bytes=500
    )
    assert err is None
    assert loaded == {"ok": True, "k": "v"}
    assert charged == 500

    # 2. File starts at 2B, then grows between pre-fstat and read to 1000B whose
    #    first 500B is a valid JSON prefix: must reject and charge strictly <= 500B.
    grow_path = tmp_path / "grow.py.meta.json"
    grow_path.write_bytes(b"{}")
    real_fstat = os.fstat
    calls = 0

    def growing_fstat(fd: int):
        nonlocal calls
        st = real_fstat(fd)
        calls += 1
        if calls == 1:
            grow_path.write_bytes(exact_payload + b" " * 500)
        return st

    monkeypatch.setattr(mg._os, "fstat", growing_fstat)
    loaded2, err2, charged2 = mg.load_bounded_receipt_for_evidence(
        grow_path, max_receipt_bytes=1024, remaining_total_bytes=500
    )
    assert loaded2 is None
    assert err2 is not None
    assert err2["code"] == "receipt_scan_budget_exceeded"
    assert charged2 <= 500

    # 3. Same concurrent growth when per-file cap is tighter than remaining budget.
    grow_file = tmp_path / "grow_file.py.meta.json"
    grow_file.write_bytes(b"{}")
    calls2 = 0

    def growing_fstat_file(fd: int):
        nonlocal calls2
        st = real_fstat(fd)
        calls2 += 1
        if calls2 == 1:
            grow_file.write_bytes(exact_payload + b" " * 500)
        return st

    monkeypatch.setattr(mg._os, "fstat", growing_fstat_file)
    loaded3, err3, charged3 = mg.load_bounded_receipt_for_evidence(
        grow_file, max_receipt_bytes=500, remaining_total_bytes=1024
    )
    assert loaded3 is None
    assert err3 is not None
    assert err3["code"] == "receipt_too_large"
    assert charged3 <= 500


def test_load_bounded_receipt_charges_partial_bytes_on_mid_read_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import contextlib
    import os

    from dspx.services import module_governance as mg

    f1 = tmp_path / "a_first.py.meta.json"
    f2 = tmp_path / "b_second.py.meta.json"
    f1.write_bytes(b"{" + b" " * 398 + b"}")
    f2.write_bytes(b"{" + b" " * 298 + b"}")
    os.utime(f1, (1_700_000_200, 1_700_000_200))
    os.utime(f2, (1_700_000_100, 1_700_000_100))

    real_open = Path.open
    opened: list[Path] = []

    class _MidReadFailingHandle:
        def __init__(self, inner) -> None:
            self._inner = inner
            self._reads = 0

        def fileno(self) -> int:
            return self._inner.fileno()

        def read(self, size: int = -1) -> bytes:
            self._reads += 1
            if self._reads == 1:
                return self._inner.read(min(size, 300))
            raise OSError("simulated mid-read I/O failure")

    @contextlib.contextmanager
    def failing_open(self: Path, mode: str = "r", *args, **kwargs):
        opened.append(self)
        with real_open(self, mode, *args, **kwargs) as inner:
            if self == f1 and "b" in mode:
                yield _MidReadFailingHandle(inner)
            else:
                yield inner

    monkeypatch.setattr(Path, "open", failing_open)

    loaded, err, charged = mg.load_bounded_receipt_for_evidence(
        f1, max_receipt_bytes=1024, remaining_total_bytes=500
    )
    assert loaded is None
    assert err is not None
    assert err["code"] == "receipt_read_failed"
    assert err["error_type"] == "OSError"
    assert charged == 300

    opened.clear()
    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=tmp_path / "missing.db",
        max_receipt_bytes=1024,
        max_total_bytes=500,
    )
    assert bundle.receipts_scanned == 1
    assert [e["code"] for e in bundle.receipt_scan_errors] == [
        "receipt_read_failed",
        "receipt_scan_budget_exceeded",
    ]
    assert bundle.receipt_scan_errors[1]["remaining_bytes"] == 200
    assert bundle.receipt_scan_errors[1]["size_bytes"] == 300
    assert opened == [f1, f2]


def test_load_bounded_receipt_charges_read_bytes_on_post_read_fstat_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from dspx.services import module_governance as mg

    f1 = tmp_path / "a_first.py.meta.json"
    f2 = tmp_path / "b_second.py.meta.json"
    f1.write_bytes(b"{" + b" " * 498 + b"}")
    f2.write_bytes(b"{" + b" " * 98 + b"}")
    os.utime(f1, (1_700_000_200, 1_700_000_200))
    os.utime(f2, (1_700_000_100, 1_700_000_100))

    real_fstat = os.fstat
    calls = 0

    def post_read_failing_fstat(fd: int):
        nonlocal calls
        calls += 1
        if calls % 2 == 0:
            raise OSError("simulated stale file handle")
        return real_fstat(fd)

    monkeypatch.setattr(mg._os, "fstat", post_read_failing_fstat)

    loaded, err, charged = mg.load_bounded_receipt_for_evidence(
        f1, max_receipt_bytes=1024, remaining_total_bytes=500
    )
    assert loaded is None
    assert err is not None
    assert err["code"] == "receipt_read_failed"
    assert err["error_type"] == "OSError"
    assert charged == 500

    calls = 0
    spec = ModuleSpec(
        name="Summarizer",
        description="Summarizes text",
        inputs=["text"],
        outputs=["summary"],
        options={"template_version": "simple-v1"},
    )
    bundle = retrieve_module_synthesis_evidence(
        spec,
        use_signature=False,
        receipts_path=tmp_path,
        oracle_index_path=tmp_path / "missing.db",
        max_receipt_bytes=1024,
        max_total_bytes=500,
    )
    assert bundle.receipts_scanned == 1
    assert [e["code"] for e in bundle.receipt_scan_errors] == [
        "receipt_read_failed",
        "receipt_scan_budget_exceeded",
    ]
    assert calls == 2
