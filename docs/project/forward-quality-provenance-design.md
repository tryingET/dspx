---
summary: "Design for truthful forward quality provenance (program-quality-provenance-v2) and output-bound jury eligibility (output-bound-jury-eligibility-v1) after AK5511 historical evidence repair (AK5525)."
read_when:
  - "Before producing, validating, or consuming forward quality provenance or output-bound jury eligibility."
  - "Before changing how DSPx separates legacy v1/test-double envelopes from review-eligible forward jury evidence."
type: "reference"
---

# Forward Quality Provenance and Output-Bound Jury Eligibility (AK5525)

## 1. Context and Invariant After AK5511

AK5511 (`aa73bbad`) repaired historical foundry evidence verification so that retained v1 closures (`program-quality-criteria-proposal-v1` and historical jury bundles) verify byte-for-byte without misrepresenting their origin or review eligibility:

- Legacy quality envelopes distinguish only `injected_test_double` vs `provider_claim_only` (`program_foundry_closure_import.py`).
- Historical closures unconditionally keep `review_eligible = false`, `claim_ceiling = "historical_bytes_only"`, and record `acceptance_not_authenticated` / `provider_output_authentication_not_retained` (`program_foundry_closure_check.py`).

AK5525 introduces the **forward-only** contract required to produce and verify truthful quality provenance and output-bound jury eligibility without ever relabeling legacy accepted or test-double envelopes.

## 2. Non-Negotiable Rules

1. **No retroactive relabeling:** Legacy `program-quality-criteria-proposal-v1` envelopes without a valid, digest-bound `program-quality-provenance-v2` record always evaluate to `review_eligible = false` (`legacy_v1_envelope_not_relabelled`).
2. **Test doubles and stubs are never review-eligible:** Any `execution_mode == "injected_test_double"` or weakest-link `provider_evidence_kind != "live"` (`stub_echo`, `authored_fixture_replay`, or unknown) fails closed to `review_eligible = false`. Attempting to mint `admission_kind = "explicit_live_effect"` over an injected test double or non-live provider is rejected at construction time.
3. **Explicit effect admission required:** Forward quality provenance must bind an explicit `effect_admission` record (`admission_id`, `admission_kind`, `admitted_by`, RFC3339 `admitted_at`, and matching `intent_sha256`).
4. **Output-bound cryptographic join:** Every stage from quality proposal -> candidate intent -> comparison outputs -> juror outputs must join by 64-hex SHA-256 digests (`raw_response_sha256`, `parsed_proposal_sha256`, `candidate_intent_sha256`, `provider_receipt_sha256`, `comparison_sha256`, `source_output_sha256`, `candidate_output_sha256`, `jury_prompt_sha256`, and each juror's `output_sha256` and `bound_comparison_sha256`).
5. **Local empirical evidence only (non-authority):** `review_eligible = true` certifies only that the local evidence chain is complete, live-admitted, and output-bound for human/owner review (`claim_ceiling = "output_bound_review_evidence_only"`). It never grants domain acceptance, winner selection, promotion, activation, or external authority mutation.

## 3. Contract Schemas

### 3.1 `program-quality-provenance-v2`

Produced by `build_forward_quality_provenance(...)` and verified by `validate_forward_quality_provenance(...)` in `packages/dspx-core/src/dspx/services/program_quality_provenance.py`:

| Field | Contract |
|---|---|
| `schema_version` | `"program-quality-provenance-v2"` |
| `proposal_binding` | Exact SHA-256 join to the validated quality proposal (`proposal_schema_version`, `proposal_status`, `intent_sha256`, `proposal_sha256`, `candidate_intent_sha256`, `envelope_sha256`, `model_response_sha256`). |
| `effect_admission` | `admission_id`, `admission_kind` (`"explicit_live_effect"` \| `"offline_stub"` \| `"injected_test_double"`), `admitted_by`, RFC3339 `admitted_at`, `intent_sha256`. |
| `provider_output_binding` | `execution_mode` (`"provider_backed"` \| `"injected_test_double"`), `provider_evidence_kind` (`"live"` \| `"authored_fixture_replay"` \| `"stub_echo"`), `request_sha256`, `raw_response_sha256`, `parsed_proposal_sha256`, `provider_receipt_sha256` (required 64-hex for `"live"`). |
| `provenance_class` | Derived deterministically: `"forward_live_output_bound"` \| `"forward_non_live_stub_or_fixture"` \| `"forward_injected_test_double"`. |
| `non_authority` | Explicit `false` flags for `acceptance_authority`, `promotion_authority`, `activation_authority`, `external_authority_mutated`, and `legacy_envelope_relabelled`. |
| `provenance_sha256` | Canonical JSON SHA-256 of the entire record excluding `provenance_sha256`. |

Fail-closed construction invariants:
- `raw_response_sha256` must equal `quality_envelope.model_execution.response_sha256`.
- `parsed_proposal_sha256` must equal `quality_envelope.identity.proposal_sha256`.
- `effect_admission.intent_sha256` must equal `quality_envelope.identity.intent_sha256`.
- `execution_mode` must match `quality_envelope.model_execution.execution_mode`.
- `admission_kind == "explicit_live_effect"` is forbidden unless `execution_mode == "provider_backed"`, `provider_evidence_kind == "live"`, and `provider_receipt_sha256` is a valid 64-hex digest.
- Secret-shaped text anywhere in the record is rejected via `validate_publisher_assertion_no_secret`.

### 3.2 `output-bound-jury-eligibility-v1`

Evaluated deterministically by `evaluate_output_bound_jury_eligibility(...)` in `packages/dspx-core/src/dspx/services/program_jury_eligibility.py`:

Inputs:
- `quality_envelope`: validated quality proposal envelope (v1 legacy or forward).
- `forward_provenance`: optional `program-quality-provenance-v2` record.
- `comparison_binding`: optional output-binding mapping (`comparison_sha256`, `candidate_intent_sha256`, `source_output_sha256`, `candidate_output_sha256`, `jury_prompt_sha256`, `provider_evidence_kind`).
- `jury_outputs`: optional sequence of juror execution records (`juror_id`, `status`, `execution_mode`, `output_sha256`, `bound_comparison_sha256`, `provider_evidence_kind`).

Eligibility rule (`review_eligible == True` iff ALL hold):
1. `quality_envelope` is valid and `status == "accepted_for_program_generation"` with `candidate_intent.options.quality_proposal.accepted is True`.
2. `forward_provenance` is present, passes `validate_forward_quality_provenance`, and has `provenance_class == "forward_live_output_bound"`.
3. `comparison_binding` is present, structurally valid, joins `candidate_intent_sha256` to `quality_envelope.identity.candidate_intent_sha256`, carries valid 64-hex hashes for `comparison_sha256`, `source_output_sha256`, `candidate_output_sha256`, and `jury_prompt_sha256`, and has `provider_evidence_kind == "live"`.
4. `jury_outputs` is non-empty, has unique `juror_id` values, and every juror has `status == "judged"`, `execution_mode == "provider_backed_model"`, valid 64-hex `output_sha256`, `bound_comparison_sha256 == comparison_binding.comparison_sha256`, and `provider_evidence_kind == "live"`.
5. Weakest-link `provider_evidence_kind` across quality provenance, comparison binding, and all juror outputs equals `"live"`.

Otherwise `review_eligible` is `False`, `claim_ceiling` is `"historical_or_unverified_ineligible"`, and `reason_codes` lists every violated invariant in sorted order.

## 4. Compatibility and Scope Boundary

- Existing `program-quality-criteria-proposal-v1` producer/validator and all AK5511 historical closure verifiers remain untouched and backward compatible.
- Atomic fresh-file writers (`write_forward_quality_provenance`, `write_output_bound_jury_eligibility`) use `atomic_publish_bytes(..., replace_existing=False)` to prevent silent overwrite of recorded provenance artifacts.
- No live provider calls, no external authority mutations, and no `docs/_core/**` changes are part of this task.
