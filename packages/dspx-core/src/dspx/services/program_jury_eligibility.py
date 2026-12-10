# summary: "Deterministically evaluates output-bound jury review eligibility (v1) without relabeling legacy envelopes."
# read_when:
#   - "Changing output-bound jury eligibility rules, weakest-link provider checks, or non-authority flags."

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from dspx.services.program_foundry_provider_evidence import (
    PROVIDER_EVIDENCE_LIVE,
    is_provider_evidence_kind,
    weakest_provider_evidence_kind,
)
from dspx.services.program_quality_contract import (
    ProgramQualityConversationError,
    validate_quality_proposal,
)
from dspx.services.program_quality_provenance import (
    ProgramQualityProvenanceError,
    is_nonempty_str,
    is_sha256,
    publish_fresh_json,
    reject_secrets,
    validate_forward_quality_provenance,
)

OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA = "output-bound-jury-eligibility-v1"

_ELIGIBILITY_NON_AUTHORITY = {
    "local_eligibility_evaluation_only": True,
    "acceptance_authority": False,
    "promotion_authority": False,
    "activation_authority": False,
    "external_authority_mutated": False,
    "legacy_envelope_relabelled": False,
}
_COMPARISON_BINDING_KEYS = frozenset(
    {
        "comparison_sha256",
        "candidate_intent_sha256",
        "source_output_sha256",
        "candidate_output_sha256",
        "jury_prompt_sha256",
        "provider_evidence_kind",
    }
)
_JUROR_OUTPUT_KEYS = frozenset(
    {
        "juror_id",
        "status",
        "execution_mode",
        "output_sha256",
        "bound_comparison_sha256",
        "provider_evidence_kind",
    }
)


def evaluate_output_bound_jury_eligibility(
    *,
    quality_envelope: Mapping[str, Any],
    forward_provenance: Mapping[str, Any] | None = None,
    comparison_binding: Mapping[str, Any] | None = None,
    jury_outputs: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate output-bound review eligibility without relabeling legacy v1."""

    reasons: set[str] = set()
    validated_proposal: dict[str, Any] | None = None
    try:
        validated_proposal = validate_quality_proposal(
            quality_envelope,
            allowed_statuses={
                "proposed_pending_acceptance",
                "accepted_for_program_generation",
                "rejected",
            },
        )
    except ProgramQualityConversationError:
        reasons.add("invalid_quality_proposal_envelope")

    quality_kind: str | None = None
    provenance_class = "legacy_v1_unprovenanced"
    provenance_sha256: str | None = None

    if validated_proposal is not None:
        if (
            validated_proposal.get("status") != "accepted_for_program_generation"
            or validated_proposal["candidate_intent"]["options"][
                "quality_proposal"
            ].get("accepted")
            is not True
        ):
            reasons.add("quality_proposal_not_accepted")
        if (
            validated_proposal["model_execution"].get("execution_mode")
            == "injected_test_double"
        ):
            reasons.add("injected_test_double_ineligible")

        if forward_provenance is None:
            reasons.add("legacy_v1_envelope_not_relabelled")
            reasons.add("missing_forward_quality_provenance")
        else:
            try:
                validated_prov = validate_forward_quality_provenance(
                    forward_provenance, quality_envelope=validated_proposal
                )
            except ProgramQualityProvenanceError:
                reasons.add("invalid_forward_quality_provenance")
            else:
                provenance_class = str(validated_prov["provenance_class"])
                provenance_sha256 = str(validated_prov["provenance_sha256"])
                quality_kind = str(
                    validated_prov["provider_output_binding"]["provider_evidence_kind"]
                )
                if provenance_class != "forward_live_output_bound":
                    reasons.add("forward_quality_provenance_not_live_output_bound")

    comparison_kind: str | None = None
    comparison_sha256: str | None = None
    if comparison_binding is None:
        reasons.add("missing_comparison_output_binding")
    elif (
        not isinstance(comparison_binding, Mapping)
        or set(comparison_binding) != _COMPARISON_BINDING_KEYS
    ):
        reasons.add("invalid_comparison_output_binding")
    else:
        c_sha = comparison_binding.get("comparison_sha256")
        ci_sha = comparison_binding.get("candidate_intent_sha256")
        s_out = comparison_binding.get("source_output_sha256")
        c_out = comparison_binding.get("candidate_output_sha256")
        p_sha = comparison_binding.get("jury_prompt_sha256")
        c_kind = comparison_binding.get("provider_evidence_kind")
        if not all(is_sha256(x) for x in (c_sha, ci_sha, s_out, c_out, p_sha)):
            reasons.add("invalid_comparison_output_hashes")
        else:
            comparison_sha256 = str(c_sha)
            if (
                validated_proposal is not None
                and ci_sha != validated_proposal["identity"]["candidate_intent_sha256"]
            ):
                reasons.add("comparison_candidate_intent_mismatch")
        if not is_provider_evidence_kind(c_kind):
            reasons.add("invalid_comparison_provider_evidence_kind")
        else:
            comparison_kind = str(c_kind)
            if comparison_kind != PROVIDER_EVIDENCE_LIVE:
                reasons.add("comparison_provider_not_live")

    juror_kinds: list[str] = []
    if not jury_outputs:
        reasons.add("missing_jury_outputs")
    else:
        seen_jurors: set[str] = set()
        for row in jury_outputs:
            if not isinstance(row, Mapping) or set(row) != _JUROR_OUTPUT_KEYS:
                reasons.add("invalid_jury_output_shape")
                continue
            juror_id = row.get("juror_id")
            if not is_nonempty_str(juror_id):
                reasons.add("invalid_jury_output_shape")
            else:
                jid = str(juror_id).strip()
                if jid in seen_jurors:
                    reasons.add("duplicate_juror_id")
                seen_jurors.add(jid)
            if row.get("status") != "judged":
                reasons.add("juror_not_judged")
            if row.get("execution_mode") != "provider_backed_model":
                reasons.add("juror_execution_mode_not_provider_backed")
            if not is_sha256(row.get("output_sha256")):
                reasons.add("invalid_juror_output_hash")
            bound_cmp = row.get("bound_comparison_sha256")
            if not is_sha256(bound_cmp) or (
                comparison_sha256 is not None and bound_cmp != comparison_sha256
            ):
                reasons.add("juror_comparison_binding_mismatch")
            j_kind = row.get("provider_evidence_kind")
            if not is_provider_evidence_kind(j_kind):
                reasons.add("invalid_juror_provider_evidence_kind")
            else:
                juror_kinds.append(str(j_kind))
                if j_kind != PROVIDER_EVIDENCE_LIVE:
                    reasons.add("juror_provider_not_live")

    weakest_kind = (
        weakest_provider_evidence_kind(quality_kind, comparison_kind, *juror_kinds)
        if quality_kind is not None and comparison_kind is not None and juror_kinds
        else None
    )
    if weakest_kind != PROVIDER_EVIDENCE_LIVE:
        reasons.add("lineage_provider_evidence_not_live")

    review_eligible = len(reasons) == 0
    verdict: dict[str, Any] = {
        "schema_version": OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA,
        "review_eligible": review_eligible,
        "claim_ceiling": (
            "output_bound_review_evidence_only"
            if review_eligible
            else "historical_or_unverified_ineligible"
        ),
        "provenance_class": provenance_class,
        "lineage_provider_evidence_kind": weakest_kind or "unknown",
        "bindings": {
            "quality_envelope_sha256": (
                validated_proposal["identity"]["envelope_sha256"]
                if validated_proposal is not None
                else None
            ),
            "forward_provenance_sha256": provenance_sha256,
            "comparison_sha256": comparison_sha256,
            "juror_count": len(jury_outputs) if jury_outputs else 0,
        },
        "reason_codes": sorted(reasons),
        "non_authority": dict(_ELIGIBILITY_NON_AUTHORITY),
    }
    reject_secrets(verdict, label="output-bound jury eligibility")
    return verdict


def write_output_bound_jury_eligibility(
    verdict: Mapping[str, Any],
    out: Path,
) -> Path:
    if (
        not isinstance(verdict, Mapping)
        or verdict.get("schema_version") != OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA
    ):
        raise ProgramQualityProvenanceError(
            f"eligibility payload schema_version must be {OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA}"
        )
    reject_secrets(verdict, label="output-bound jury eligibility")
    return publish_fresh_json(verdict, out, label="output-bound jury eligibility")


__all__ = [
    "OUTPUT_BOUND_JURY_ELIGIBILITY_SCHEMA",
    "evaluate_output_bound_jury_eligibility",
    "write_output_bound_jury_eligibility",
]
