# summary: "Tests forward quality provenance (v2) and output-bound jury eligibility (v1) without relabeling legacy envelopes."

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from dspx.provider_contract import (
    EffectDisposition,
    ProviderRequest,
    ProviderResult,
)
from dspx.services.program_quality_contract import (
    identity_for,
    set_quality_proposal_decision,
    sha256_text,
)
from dspx.services.program_quality_conversation import (
    propose_program_quality_criteria,
)
from dspx.services.program_jury_eligibility import (
    OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA,
    evaluate_output_bound_jury_eligibility,
    write_output_bound_jury_eligibility,
)
from dspx.services.program_quality_provenance import (
    PROGRAM_QUALITY_PROVENANCE_SCHEMA,
    ProgramQualityProvenanceError,
    build_forward_quality_provenance,
    validate_forward_quality_provenance,
    write_forward_quality_provenance,
)

_HEX_A = "a" * 64
_HEX_B = "b" * 64
_HEX_C = "c" * 64
_HEX_D = "d" * 64
_HEX_E = "e" * 64
_HEX_F = "f" * 64


class _StubProvider:
    model = "codex/gpt-5.6-sol"

    def invoke(self, request: ProviderRequest) -> ProviderResult:
        payload = {
            "metric": "concept_coverage",
            "quality_criteria": [
                {
                    "id": "helpful_response",
                    "output_field": "response",
                    "evaluator": "concept_coverage",
                    "required_concept_groups": [
                        ["resolution", "next step"],
                        ["billing", "technical"],
                    ],
                    "forbidden_concepts": ["guaranteed refund"],
                    "min_score": 1.0,
                }
            ],
            "rationale": "Classify issue and provide concrete next step.",
            "clarifying_questions": [],
        }
        return ProviderResult(
            text=json.dumps(payload),
            model=self.model,
            effect_disposition=EffectDisposition.COMPLETED_SUCCESS,
            usage={"input_tokens": 90, "output_tokens": 40},
        )

    def dump_state(self) -> dict[str, object]:
        return {"kind": "quality-provenance-test-double"}


def _accepted_envelope(*, execution_mode: str = "provider_backed") -> dict[str, Any]:
    pending = propose_program_quality_criteria(
        "Route support tickets by classifying billing versus technical issues, then draft a helpful response.",
        lm=_StubProvider(),
    )
    if execution_mode != pending["model_execution"]["execution_mode"]:
        rebuilt = copy.deepcopy(pending)
        rebuilt["model_execution"]["execution_mode"] = execution_mode
        rebuilt["identity"] = identity_for(rebuilt)
        pending = rebuilt
    return set_quality_proposal_decision(pending, decision="accept")


def _live_admission(envelope: dict[str, Any]) -> dict[str, Any]:
    return {
        "admission_id": "adm-ak5525-001",
        "admission_kind": "explicit_live_effect",
        "admitted_by": "agy-session-test-owner",
        "admitted_at": "2026-12-10T09:00:00+00:00",
        "intent_sha256": envelope["identity"]["intent_sha256"],
    }


def _live_output_binding(envelope: dict[str, Any]) -> dict[str, Any]:
    return {
        "execution_mode": "provider_backed",
        "provider_evidence_kind": "live",
        "request_sha256": _HEX_A,
        "raw_response_sha256": envelope["identity"]["model_response_sha256"],
        "parsed_proposal_sha256": envelope["identity"]["proposal_sha256"],
        "provider_receipt_sha256": _HEX_B,
    }


def _live_comparison_binding(envelope: dict[str, Any]) -> dict[str, Any]:
    return {
        "comparison_sha256": _HEX_C,
        "candidate_intent_sha256": envelope["identity"]["candidate_intent_sha256"],
        "source_output_sha256": _HEX_D,
        "candidate_output_sha256": _HEX_E,
        "jury_prompt_sha256": _HEX_F,
        "provider_evidence_kind": "live",
    }


def _live_jury_outputs(comparison_sha256: str = _HEX_C) -> list[dict[str, Any]]:
    return [
        {
            "juror_id": "juror-1",
            "status": "judged",
            "execution_mode": "provider_backed_model",
            "output_sha256": sha256_text("juror-1-output"),
            "bound_comparison_sha256": comparison_sha256,
            "provider_evidence_kind": "live",
        },
        {
            "juror_id": "juror-2",
            "status": "judged",
            "execution_mode": "provider_backed_model",
            "output_sha256": sha256_text("juror-2-output"),
            "bound_comparison_sha256": comparison_sha256,
            "provider_evidence_kind": "live",
        },
    ]


def test_legacy_v1_envelope_never_relabelled_and_ineligible() -> None:
    envelope = _accepted_envelope(execution_mode="provider_backed")
    verdict = evaluate_output_bound_jury_eligibility(
        quality_envelope=envelope,
        forward_provenance=None,
        comparison_binding=_live_comparison_binding(envelope),
        jury_outputs=_live_jury_outputs(),
    )
    assert verdict["schema_version"] == OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA
    assert verdict["review_eligible"] is False
    assert verdict["claim_ceiling"] == "historical_or_unverified_ineligible"
    assert verdict["provenance_class"] == "legacy_v1_unprovenanced"
    assert "legacy_v1_envelope_not_relabelled" in verdict["reason_codes"]
    assert "missing_forward_quality_provenance" in verdict["reason_codes"]
    assert verdict["non_authority"]["legacy_envelope_relabelled"] is False
    assert verdict["non_authority"]["promotion_authority"] is False


def test_injected_test_double_cannot_claim_explicit_live_effect() -> None:
    envelope = _accepted_envelope(execution_mode="injected_test_double")
    with pytest.raises(ProgramQualityProvenanceError, match="injected_test_double"):
        build_forward_quality_provenance(
            envelope,
            effect_admission=_live_admission(envelope),
            provider_output_binding={
                **_live_output_binding(envelope),
                "execution_mode": "injected_test_double",
            },
        )


def test_injected_test_double_honest_provenance_remains_ineligible() -> None:
    envelope = _accepted_envelope(execution_mode="injected_test_double")
    prov = build_forward_quality_provenance(
        envelope,
        effect_admission={
            **_live_admission(envelope),
            "admission_kind": "injected_test_double",
        },
        provider_output_binding={
            **_live_output_binding(envelope),
            "execution_mode": "injected_test_double",
            "provider_evidence_kind": "stub_echo",
            "provider_receipt_sha256": None,
        },
    )
    assert prov["schema_version"] == PROGRAM_QUALITY_PROVENANCE_SCHEMA
    assert prov["provenance_class"] == "forward_injected_test_double"
    verdict = evaluate_output_bound_jury_eligibility(
        quality_envelope=envelope,
        forward_provenance=prov,
        comparison_binding=_live_comparison_binding(envelope),
        jury_outputs=_live_jury_outputs(),
    )
    assert verdict["review_eligible"] is False
    assert "injected_test_double_ineligible" in verdict["reason_codes"]
    assert "forward_quality_provenance_not_live_output_bound" in verdict["reason_codes"]
    assert verdict["lineage_provider_evidence_kind"] == "stub_echo"


def test_full_forward_live_output_bound_chain_is_review_eligible() -> None:
    envelope = _accepted_envelope(execution_mode="provider_backed")
    prov = build_forward_quality_provenance(
        envelope,
        effect_admission=_live_admission(envelope),
        provider_output_binding=_live_output_binding(envelope),
    )
    assert prov["provenance_class"] == "forward_live_output_bound"
    validated = validate_forward_quality_provenance(prov, quality_envelope=envelope)
    assert validated == prov

    verdict = evaluate_output_bound_jury_eligibility(
        quality_envelope=envelope,
        forward_provenance=prov,
        comparison_binding=_live_comparison_binding(envelope),
        jury_outputs=_live_jury_outputs(),
    )
    assert verdict["review_eligible"] is True
    assert verdict["claim_ceiling"] == "output_bound_review_evidence_only"
    assert verdict["provenance_class"] == "forward_live_output_bound"
    assert verdict["lineage_provider_evidence_kind"] == "live"
    assert verdict["reason_codes"] == []
    assert verdict["bindings"]["juror_count"] == 2
    assert verdict["non_authority"] == {
        "local_eligibility_evaluation_only": True,
        "acceptance_authority": False,
        "promotion_authority": False,
        "activation_authority": False,
        "external_authority_mutated": False,
        "legacy_envelope_relabelled": False,
    }


def test_validation_rejects_tampered_digest_missing_receipt_and_naive_timestamp() -> (
    None
):
    envelope = _accepted_envelope(execution_mode="provider_backed")
    prov = build_forward_quality_provenance(
        envelope,
        effect_admission=_live_admission(envelope),
        provider_output_binding=_live_output_binding(envelope),
    )

    tampered = copy.deepcopy(prov)
    tampered["provenance_sha256"] = _HEX_A
    with pytest.raises(ProgramQualityProvenanceError, match="digest mismatch"):
        validate_forward_quality_provenance(tampered, quality_envelope=envelope)

    with pytest.raises(ProgramQualityProvenanceError, match="provider_receipt_sha256"):
        build_forward_quality_provenance(
            envelope,
            effect_admission=_live_admission(envelope),
            provider_output_binding={
                **_live_output_binding(envelope),
                "provider_receipt_sha256": None,
            },
        )

    with pytest.raises(ProgramQualityProvenanceError, match="RFC3339"):
        build_forward_quality_provenance(
            envelope,
            effect_admission={
                **_live_admission(envelope),
                "admitted_at": "2026-12-10T09:00:00",
            },
            provider_output_binding=_live_output_binding(envelope),
        )


def test_eligibility_fails_closed_on_mismatched_comparison_failed_juror_or_stub() -> (
    None
):
    envelope = _accepted_envelope(execution_mode="provider_backed")
    prov = build_forward_quality_provenance(
        envelope,
        effect_admission=_live_admission(envelope),
        provider_output_binding=_live_output_binding(envelope),
    )

    bad_comparison = {
        **_live_comparison_binding(envelope),
        "candidate_intent_sha256": _HEX_A,
    }
    bad_jurors = _live_jury_outputs()
    bad_jurors[1]["status"] = "failed"
    bad_jurors[1]["provider_evidence_kind"] = "authored_fixture_replay"

    verdict = evaluate_output_bound_jury_eligibility(
        quality_envelope=envelope,
        forward_provenance=prov,
        comparison_binding=bad_comparison,
        jury_outputs=bad_jurors,
    )
    assert verdict["review_eligible"] is False
    assert "comparison_candidate_intent_mismatch" in verdict["reason_codes"]
    assert "juror_not_judged" in verdict["reason_codes"]
    assert "juror_provider_not_live" in verdict["reason_codes"]
    assert "lineage_provider_evidence_not_live" in verdict["reason_codes"]
    assert verdict["lineage_provider_evidence_kind"] == "authored_fixture_replay"


def test_unaccepted_proposal_and_secret_shaped_admission_rejected() -> None:
    pending = propose_program_quality_criteria(
        "Route support tickets by classifying billing versus technical issues, then draft a helpful response.",
        lm=_StubProvider(),
    )
    rebuilt = copy.deepcopy(pending)
    rebuilt["model_execution"]["execution_mode"] = "provider_backed"
    rebuilt["identity"] = identity_for(rebuilt)
    prov = build_forward_quality_provenance(
        rebuilt,
        effect_admission=_live_admission(rebuilt),
        provider_output_binding=_live_output_binding(rebuilt),
    )
    verdict = evaluate_output_bound_jury_eligibility(
        quality_envelope=rebuilt,
        forward_provenance=prov,
        comparison_binding=_live_comparison_binding(rebuilt),
        jury_outputs=_live_jury_outputs(),
    )
    assert verdict["review_eligible"] is False
    assert "quality_proposal_not_accepted" in verdict["reason_codes"]

    with pytest.raises(ProgramQualityProvenanceError, match="secret-shaped"):
        build_forward_quality_provenance(
            rebuilt,
            effect_admission={
                **_live_admission(rebuilt),
                "admitted_by": "api_key=sk-1234567890abcdefghijklmnop",
            },
            provider_output_binding=_live_output_binding(rebuilt),
        )


def test_atomic_fresh_writers_refuse_overwrite(tmp_path: Path) -> None:
    envelope = _accepted_envelope(execution_mode="provider_backed")
    prov = build_forward_quality_provenance(
        envelope,
        effect_admission=_live_admission(envelope),
        provider_output_binding=_live_output_binding(envelope),
    )
    verdict = evaluate_output_bound_jury_eligibility(
        quality_envelope=envelope,
        forward_provenance=prov,
        comparison_binding=_live_comparison_binding(envelope),
        jury_outputs=_live_jury_outputs(),
    )

    prov_path = tmp_path / "quality-provenance.json"
    elig_path = tmp_path / "jury-eligibility.json"
    write_forward_quality_provenance(prov, quality_envelope=envelope, out=prov_path)
    write_output_bound_jury_eligibility(verdict, elig_path)

    assert json.loads(prov_path.read_text(encoding="utf-8")) == prov
    assert json.loads(elig_path.read_text(encoding="utf-8")) == verdict

    with pytest.raises(ProgramQualityProvenanceError, match="already exists"):
        write_forward_quality_provenance(prov, quality_envelope=envelope, out=prov_path)
    with pytest.raises(ProgramQualityProvenanceError, match="already exists"):
        write_output_bound_jury_eligibility(verdict, elig_path)
