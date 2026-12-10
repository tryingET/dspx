# summary: "Builds and validates forward quality provenance (v2) without relabeling legacy envelopes."
# read_when:
#   - "Changing forward quality provenance, effect admission, or provider output binding."

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping

from dspx.services.artifact_boundary import atomic_publish_bytes
from dspx.services.program_foundry_provider_evidence import (
    PROVIDER_EVIDENCE_LIVE,
    is_provider_evidence_kind,
)
from dspx.services.program_oracle_secret_policy import (
    ProgramOracleSecretPolicyError,
    validate_publisher_assertion_no_secret,
)
from dspx.services.program_quality_contract import (
    ProgramQualityConversationError,
    canonical_json,
    sha256_text,
    validate_quality_proposal,
)

PROGRAM_QUALITY_PROVENANCE_SCHEMA = "program-quality-provenance-v2"

_ADMISSION_KINDS = frozenset(
    {"explicit_live_effect", "offline_stub", "injected_test_double"}
)
_EXECUTION_MODES = frozenset({"provider_backed", "injected_test_double"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$"
)
_PROVENANCE_NON_AUTHORITY = {
    "acceptance_authority": False,
    "promotion_authority": False,
    "activation_authority": False,
    "external_authority_mutated": False,
    "legacy_envelope_relabelled": False,
}
_EFFECT_ADMISSION_KEYS = frozenset(
    {"admission_id", "admission_kind", "admitted_by", "admitted_at", "intent_sha256"}
)
_PROVIDER_OUTPUT_BINDING_KEYS = frozenset(
    {
        "execution_mode",
        "provider_evidence_kind",
        "request_sha256",
        "raw_response_sha256",
        "parsed_proposal_sha256",
        "provider_receipt_sha256",
    }
)
_PROVENANCE_TOP_KEYS = frozenset(
    {
        "schema_version",
        "proposal_binding",
        "effect_admission",
        "provider_output_binding",
        "provenance_class",
        "non_authority",
        "provenance_sha256",
    }
)


class ProgramQualityProvenanceError(ValueError):
    """Raised when forward quality provenance or eligibility inputs are invalid."""


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_rfc3339(value: object) -> bool:
    if not isinstance(value, str) or not _RFC3339_RE.fullmatch(value):
        return False
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    if "." in normalized:
        head, tail = normalized.split(".", 1)
        sign_idx = max(tail.find("+"), tail.find("-"))
        normalized = f"{head}.{tail[:sign_idx][:6]}{tail[sign_idx:]}"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return False
    offset_delta = parsed.utcoffset()
    return offset_delta is not None and abs(offset_delta.total_seconds()) < 86400


def reject_secrets(payload: Mapping[str, Any], *, label: str) -> None:
    try:
        validate_publisher_assertion_no_secret(canonical_json(dict(payload)))
    except ProgramOracleSecretPolicyError as exc:
        raise ProgramQualityProvenanceError(
            f"{label} appears to contain secret-shaped content"
        ) from exc


def publish_fresh_json(payload: Mapping[str, Any], out: Path, *, label: str) -> Path:
    target = Path(os.path.abspath(out.expanduser()))
    content = (
        json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")

    def _require_fresh() -> None:
        if os.path.lexists(target):
            raise ProgramQualityProvenanceError(
                f"{label} output already exists: {target}"
            )

    atomic_publish_bytes(
        target,
        content,
        label=label,
        precommit=_require_fresh,
        error_type=ProgramQualityProvenanceError,
        replace_existing=False,
    )
    return target


def _proposal_binding(validated_proposal: Mapping[str, Any]) -> dict[str, Any]:
    identity = validated_proposal["identity"]
    return {
        "proposal_schema_version": validated_proposal["schema_version"],
        "proposal_status": validated_proposal["status"],
        "intent_sha256": identity["intent_sha256"],
        "proposal_sha256": identity["proposal_sha256"],
        "candidate_intent_sha256": identity["candidate_intent_sha256"],
        "envelope_sha256": identity["envelope_sha256"],
        "model_response_sha256": identity["model_response_sha256"],
    }


def _classify_provenance(
    *,
    execution_mode: str,
    provider_evidence_kind: str,
    admission_kind: str,
    provider_receipt_sha256: str | None,
) -> str:
    if execution_mode == "injected_test_double":
        return "forward_injected_test_double"
    if (
        admission_kind == "explicit_live_effect"
        and provider_evidence_kind == PROVIDER_EVIDENCE_LIVE
        and is_sha256(provider_receipt_sha256)
    ):
        return "forward_live_output_bound"
    return "forward_non_live_stub_or_fixture"


def _validate_effect_admission(
    admission: Mapping[str, Any], *, expected_intent_sha256: str
) -> dict[str, str]:
    if not isinstance(admission, Mapping) or set(admission) != _EFFECT_ADMISSION_KEYS:
        raise ProgramQualityProvenanceError(
            "effect_admission must contain exact required keys"
        )
    admission_id = admission.get("admission_id")
    admission_kind = admission.get("admission_kind")
    admitted_by = admission.get("admitted_by")
    admitted_at = admission.get("admitted_at")
    intent_sha256 = admission.get("intent_sha256")
    if not is_nonempty_str(admission_id):
        raise ProgramQualityProvenanceError("effect_admission.admission_id is required")
    if not isinstance(admission_kind, str) or admission_kind not in _ADMISSION_KINDS:
        raise ProgramQualityProvenanceError(
            f"effect_admission.admission_kind is invalid: {admission_kind!r}"
        )
    if not is_nonempty_str(admitted_by):
        raise ProgramQualityProvenanceError("effect_admission.admitted_by is required")
    if not _is_rfc3339(admitted_at):
        raise ProgramQualityProvenanceError(
            "effect_admission.admitted_at must be a valid RFC3339 timestamp with offset"
        )
    if not is_sha256(intent_sha256) or intent_sha256 != expected_intent_sha256:
        raise ProgramQualityProvenanceError(
            "effect_admission.intent_sha256 does not match quality proposal intent"
        )
    return {
        "admission_id": str(admission_id).strip(),
        "admission_kind": admission_kind,
        "admitted_by": str(admitted_by).strip(),
        "admitted_at": str(admitted_at),
        "intent_sha256": str(intent_sha256),
    }


def _validate_provider_output_binding(
    binding: Mapping[str, Any],
    *,
    expected_execution_mode: str,
    expected_response_sha256: str,
    expected_proposal_sha256: str,
    admission_kind: str,
) -> dict[str, str | None]:
    if (
        not isinstance(binding, Mapping)
        or set(binding) != _PROVIDER_OUTPUT_BINDING_KEYS
    ):
        raise ProgramQualityProvenanceError(
            "provider_output_binding must contain exact required keys"
        )
    execution_mode = binding.get("execution_mode")
    evidence_kind = binding.get("provider_evidence_kind")
    request_sha256 = binding.get("request_sha256")
    raw_response_sha256 = binding.get("raw_response_sha256")
    parsed_proposal_sha256 = binding.get("parsed_proposal_sha256")
    provider_receipt_sha256 = binding.get("provider_receipt_sha256")

    if not isinstance(execution_mode, str) or execution_mode not in _EXECUTION_MODES:
        raise ProgramQualityProvenanceError(
            f"provider_output_binding.execution_mode is invalid: {execution_mode!r}"
        )
    if execution_mode != expected_execution_mode:
        raise ProgramQualityProvenanceError(
            "provider_output_binding.execution_mode does not match quality proposal"
        )
    if not is_provider_evidence_kind(evidence_kind):
        raise ProgramQualityProvenanceError(
            f"provider_output_binding.provider_evidence_kind is invalid: {evidence_kind!r}"
        )
    if not is_sha256(request_sha256):
        raise ProgramQualityProvenanceError(
            "provider_output_binding.request_sha256 must be a 64-hex sha256"
        )
    if raw_response_sha256 != expected_response_sha256:
        raise ProgramQualityProvenanceError(
            "provider_output_binding.raw_response_sha256 does not match quality proposal"
        )
    if parsed_proposal_sha256 != expected_proposal_sha256:
        raise ProgramQualityProvenanceError(
            "provider_output_binding.parsed_proposal_sha256 does not match quality proposal"
        )
    if provider_receipt_sha256 is not None and not is_sha256(provider_receipt_sha256):
        raise ProgramQualityProvenanceError(
            "provider_output_binding.provider_receipt_sha256 must be null or 64-hex sha256"
        )
    if execution_mode == "injected_test_double" and (
        admission_kind == "explicit_live_effect"
        or evidence_kind == PROVIDER_EVIDENCE_LIVE
    ):
        raise ProgramQualityProvenanceError(
            "injected_test_double execution cannot claim explicit_live_effect or live evidence"
        )
    if admission_kind == "explicit_live_effect":
        if evidence_kind != PROVIDER_EVIDENCE_LIVE:
            raise ProgramQualityProvenanceError(
                "explicit_live_effect admission requires provider_evidence_kind='live'"
            )
        if not is_sha256(provider_receipt_sha256):
            raise ProgramQualityProvenanceError(
                "explicit_live_effect admission requires non-null provider_receipt_sha256"
            )
    return {
        "execution_mode": execution_mode,
        "provider_evidence_kind": str(evidence_kind),
        "request_sha256": str(request_sha256),
        "raw_response_sha256": str(raw_response_sha256),
        "parsed_proposal_sha256": str(parsed_proposal_sha256),
        "provider_receipt_sha256": (
            str(provider_receipt_sha256)
            if provider_receipt_sha256 is not None
            else None
        ),
    }


def _provenance_digest(body: Mapping[str, Any]) -> str:
    return sha256_text(
        canonical_json({k: v for k, v in body.items() if k != "provenance_sha256"})
    )


def build_forward_quality_provenance(
    quality_envelope: Mapping[str, Any],
    *,
    effect_admission: Mapping[str, Any],
    provider_output_binding: Mapping[str, Any],
) -> dict[str, Any]:
    """Build and digest-seal a forward program-quality-provenance-v2 record."""

    try:
        validated = validate_quality_proposal(
            quality_envelope,
            allowed_statuses={
                "proposed_pending_acceptance",
                "accepted_for_program_generation",
                "rejected",
            },
        )
    except ProgramQualityConversationError as exc:
        raise ProgramQualityProvenanceError(
            f"invalid quality proposal envelope: {exc}"
        ) from exc

    binding = _proposal_binding(validated)
    admission = _validate_effect_admission(
        effect_admission, expected_intent_sha256=binding["intent_sha256"]
    )
    execution_mode = str(validated["model_execution"].get("execution_mode") or "")
    output_binding = _validate_provider_output_binding(
        provider_output_binding,
        expected_execution_mode=execution_mode,
        expected_response_sha256=binding["model_response_sha256"],
        expected_proposal_sha256=binding["proposal_sha256"],
        admission_kind=admission["admission_kind"],
    )
    provenance_class = _classify_provenance(
        execution_mode=str(output_binding["execution_mode"]),
        provider_evidence_kind=str(output_binding["provider_evidence_kind"]),
        admission_kind=admission["admission_kind"],
        provider_receipt_sha256=output_binding["provider_receipt_sha256"],
    )
    body: dict[str, Any] = {
        "schema_version": PROGRAM_QUALITY_PROVENANCE_SCHEMA,
        "proposal_binding": binding,
        "effect_admission": admission,
        "provider_output_binding": output_binding,
        "provenance_class": provenance_class,
        "non_authority": dict(_PROVENANCE_NON_AUTHORITY),
    }
    reject_secrets(body, label="forward quality provenance")
    body["provenance_sha256"] = _provenance_digest(body)
    return body


def validate_forward_quality_provenance(
    provenance: Mapping[str, Any],
    *,
    quality_envelope: Mapping[str, Any],
) -> dict[str, Any]:
    """Fail-closed validation of program-quality-provenance-v2 against a quality proposal."""

    if not isinstance(provenance, Mapping) or set(provenance) != _PROVENANCE_TOP_KEYS:
        raise ProgramQualityProvenanceError(
            "forward quality provenance must contain exact required top-level keys"
        )
    if provenance.get("schema_version") != PROGRAM_QUALITY_PROVENANCE_SCHEMA:
        raise ProgramQualityProvenanceError(
            f"forward quality provenance schema_version must be {PROGRAM_QUALITY_PROVENANCE_SCHEMA}"
        )
    if provenance.get("non_authority") != _PROVENANCE_NON_AUTHORITY:
        raise ProgramQualityProvenanceError(
            "forward quality provenance non_authority posture mismatch"
        )
    rebuilt = build_forward_quality_provenance(
        quality_envelope,
        effect_admission=provenance["effect_admission"],
        provider_output_binding=provenance["provider_output_binding"],
    )
    if provenance.get("proposal_binding") != rebuilt["proposal_binding"]:
        raise ProgramQualityProvenanceError(
            "forward quality provenance proposal_binding mismatch"
        )
    if provenance.get("provenance_class") != rebuilt["provenance_class"]:
        raise ProgramQualityProvenanceError(
            "forward quality provenance provenance_class mismatch"
        )
    if provenance.get("provenance_sha256") != rebuilt["provenance_sha256"]:
        raise ProgramQualityProvenanceError(
            "forward quality provenance digest mismatch"
        )
    return rebuilt


def write_forward_quality_provenance(
    provenance: Mapping[str, Any],
    *,
    quality_envelope: Mapping[str, Any],
    out: Path,
) -> Path:
    validated = validate_forward_quality_provenance(
        provenance, quality_envelope=quality_envelope
    )
    return publish_fresh_json(validated, out, label="forward quality provenance")


__all__ = [
    "PROGRAM_QUALITY_PROVENANCE_SCHEMA",
    "ProgramQualityProvenanceError",
    "build_forward_quality_provenance",
    "is_nonempty_str",
    "is_sha256",
    "publish_fresh_json",
    "reject_secrets",
    "validate_forward_quality_provenance",
    "write_forward_quality_provenance",
]
