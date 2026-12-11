# summary: "Descriptive calibration scorecard CLI joining picks.json, card digests, and outcome receipts."
# read_when:
#   - "Changing steward pick-vs-outcome descriptive calibration joins or denominator accounting."

"""Descriptive calibration scorecard CLI for Steward picks + decision cards + outcome receipts (AK10099).

Strictly descriptive (NEVER causal):
  - Joins picks.json + decision-card digest + independently supplied outcome receipts
    using typed target_id (e.g. 'decision:187', 'task:8119', 'thread:t-abc123').
  - Preserves explicit unknown/excluded denominators so missing cards, digest mismatches,
    pending outcomes, or malformed receipts are never silently dropped.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from dspx.steward_cards import compute_card_digest, validate_decision_card

CALIBRATION_SCHEMA = "steward.calibration-scorecard/1"
MAX_STDIN_BYTES = 262_144
VALID_OUTCOMES = frozenset(
    {"succeeded", "regressed", "reversed", "inconclusive", "unknown"}
)
RESOLVED_OUTCOMES = frozenset({"succeeded", "regressed", "reversed"})


def _extract_target_id(record: dict[str, Any]) -> str | None:
    for key in ("target_id", "item_id"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    tid = record.get("task_id")
    if isinstance(tid, int) and not isinstance(tid, bool):
        return f"task:{tid}"
    return None


def _index_cards(
    cards_raw: list[Any],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]], int]:
    """Index cards by (target_id, digest) and by digest alone."""
    by_target_digest: dict[tuple[str, str], dict[str, Any]] = {}
    by_digest: dict[str, dict[str, Any]] = {}
    invalid_cards = 0
    for item in cards_raw:
        if not isinstance(item, dict):
            invalid_cards += 1
            continue
        supplied_digest = item.get("card_digest")
        card_payload = item.get("card") if isinstance(item.get("card"), dict) else item
        try:
            validated = validate_decision_card(card_payload)
        except ValueError:
            invalid_cards += 1
            continue
        digest = compute_card_digest(validated)
        if (
            isinstance(supplied_digest, str)
            and supplied_digest.strip()
            and supplied_digest.strip() != digest
        ):
            invalid_cards += 1
            continue
        entry = {"card": validated, "digest": digest}
        by_target_digest[(validated["target_id"], digest)] = entry
        by_digest[digest] = entry
    return by_target_digest, by_digest, invalid_cards


def _index_outcomes(outcomes_raw: list[Any]) -> tuple[dict[str, dict[str, Any]], int]:
    """Index independently supplied outcome receipts by typed target_id."""
    by_target: dict[str, dict[str, Any]] = {}
    invalid_receipts = 0
    for rec in outcomes_raw:
        if not isinstance(rec, dict):
            invalid_receipts += 1
            continue
        target_id = _extract_target_id(rec)
        outcome = rec.get("outcome")
        if (
            not target_id
            or not isinstance(outcome, str)
            or outcome.strip() not in VALID_OUTCOMES
        ):
            invalid_receipts += 1
            continue
        by_target[target_id] = {
            "target_id": target_id,
            "outcome": outcome.strip(),
            "card_digest": rec.get("card_digest")
            if isinstance(rec.get("card_digest"), str)
            else None,
            "receipt_ref": str(rec.get("receipt_ref") or ""),
        }
    return by_target, invalid_receipts


def _empty_bucket() -> dict[str, Any]:
    return {
        "evaluable_count": 0,
        "followed_recommendation_count": 0,
        "overrode_recommendation_count": 0,
        "non_option_pick_count": 0,
        "outcome_counts": {k: 0 for k in sorted(VALID_OUTCOMES)},
        "followed_succeeded_count": 0,
        "overrode_succeeded_count": 0,
        "followed_succeeded_rate": None,
        "overrode_succeeded_rate": None,
    }


def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    fc = bucket["followed_recommendation_count"]
    oc = bucket["overrode_recommendation_count"]
    bucket["followed_succeeded_rate"] = (
        round(bucket["followed_succeeded_count"] / fc, 4) if fc > 0 else None
    )
    bucket["overrode_succeeded_rate"] = (
        round(bucket["overrode_succeeded_count"] / oc, 4) if oc > 0 else None
    )
    return bucket


def calibrate_picks(
    *,
    picks: list[Any],
    cards: list[Any],
    outcomes: list[Any],
) -> dict[str, Any]:
    """Compute a descriptive-only scorecard joining picks, card digests, and outcome receipts."""
    by_target_digest, by_digest, invalid_cards = _index_cards(cards)
    outcomes_by_target, invalid_receipts = _index_outcomes(outcomes)

    denominators = {
        "total_picks": len(picks),
        "excluded_invalid_pick": 0,
        "excluded_missing_card_digest": 0,
        "excluded_card_not_found": 0,
        "excluded_digest_target_mismatch": 0,
        "excluded_outcome_digest_mismatch": 0,
        "unknown_outcome_missing": 0,
        "unknown_outcome_unresolved": 0,
        "evaluable_count": 0,
        "invalid_cards_ignored": invalid_cards,
        "invalid_outcome_receipts_ignored": invalid_receipts,
    }

    overall = _empty_bucket()
    by_framework: dict[str, dict[str, Any]] = {}
    joined_rows: list[dict[str, Any]] = []

    for pick in picks:
        if not isinstance(pick, dict):
            denominators["excluded_invalid_pick"] += 1
            continue
        target_id = _extract_target_id(pick)
        decision_pick = pick.get("decision_pick")
        if (
            not target_id
            or not isinstance(decision_pick, str)
            or not decision_pick.strip()
        ):
            denominators["excluded_invalid_pick"] += 1
            continue
        decision_pick = decision_pick.strip()

        pick_digest = pick.get("card_digest")
        if not isinstance(pick_digest, str) or not pick_digest.strip():
            denominators["excluded_missing_card_digest"] += 1
            continue
        pick_digest = pick_digest.strip()

        card_entry = by_target_digest.get((target_id, pick_digest))
        if card_entry is None:
            if pick_digest in by_digest:
                denominators["excluded_digest_target_mismatch"] += 1
            else:
                denominators["excluded_card_not_found"] += 1
            continue

        outcome_rec = outcomes_by_target.get(target_id)
        if outcome_rec is None:
            denominators["unknown_outcome_missing"] += 1
            continue
        if outcome_rec["card_digest"] and outcome_rec["card_digest"] != pick_digest:
            denominators["excluded_outcome_digest_mismatch"] += 1
            continue

        outcome_val = outcome_rec["outcome"]
        if outcome_val not in RESOLVED_OUTCOMES:
            denominators["unknown_outcome_unresolved"] += 1
            continue

        card = card_entry["card"]
        framework = str(card["generated_by"])
        fw_bucket = by_framework.setdefault(framework, _empty_bucket())
        denominators["evaluable_count"] += 1

        recommended_opt = f"option:{card['recommended']}"
        alignment = "non_option"
        if decision_pick.startswith("option:"):
            alignment = "followed" if decision_pick == recommended_opt else "overrode"

        for bucket in (overall, fw_bucket):
            bucket["evaluable_count"] += 1
            bucket["outcome_counts"][outcome_val] += 1
            if alignment == "followed":
                bucket["followed_recommendation_count"] += 1
                if outcome_val == "succeeded":
                    bucket["followed_succeeded_count"] += 1
            elif alignment == "overrode":
                bucket["overrode_recommendation_count"] += 1
                if outcome_val == "succeeded":
                    bucket["overrode_succeeded_count"] += 1
            else:
                bucket["non_option_pick_count"] += 1

        joined_rows.append(
            {
                "target_id": target_id,
                "framework": framework,
                "card_digest": pick_digest,
                "decision_pick": decision_pick,
                "recommended": recommended_opt,
                "alignment": alignment,
                "outcome": outcome_val,
                "receipt_ref": outcome_rec["receipt_ref"],
            }
        )

    _finalize_bucket(overall)
    for bucket in by_framework.values():
        _finalize_bucket(bucket)

    return {
        "schema": CALIBRATION_SCHEMA,
        "analysis_type": "descriptive_only_not_causal",
        "causal_claim_permitted": False,
        "disclaimer": (
            "Descriptive scorecard only; observational pick-vs-outcome counts and rates "
            "do not establish causal lift or model superiority."
        ),
        "denominators": denominators,
        "overall": overall,
        "by_framework": by_framework,
        "joined_rows": joined_rows,
    }


def _load_json_file(path: str) -> list[Any]:
    raw = Path(path).read_text(encoding="utf-8")
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, list) else [parsed]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Descriptive calibration scorecard CLI (picks + cards + outcomes)"
    )
    parser.add_argument(
        "--picks",
        help="Path to picks.json (if omitted, read combined JSON object from stdin)",
    )
    parser.add_argument("--cards", help="Path to decision-cards JSON file")
    parser.add_argument("--outcomes", help="Path to outcome receipts JSON file")
    parser.add_argument(
        "--pretty", action="store_true", help="Pretty-print JSON output"
    )
    args = parser.parse_args(argv)

    try:
        if args.picks or args.cards or args.outcomes:
            if not (args.picks and args.cards and args.outcomes):
                raise ValueError(
                    "--picks, --cards, and --outcomes must all be provided together"
                )
            picks = _load_json_file(args.picks)
            cards = _load_json_file(args.cards)
            outcomes = _load_json_file(args.outcomes)
        else:
            raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
            if len(raw) > MAX_STDIN_BYTES:
                raise ValueError(f"stdin payload exceeds {MAX_STDIN_BYTES} bytes")
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(
                    "stdin JSON must be an object with picks, cards, and outcomes lists"
                )
            picks = payload.get("picks", [])
            cards = payload.get("cards", [])
            outcomes = payload.get("outcomes", [])
            if not (
                isinstance(picks, list)
                and isinstance(cards, list)
                and isinstance(outcomes, list)
            ):
                raise ValueError("picks, cards, and outcomes must each be JSON lists")

        scorecard = calibrate_picks(picks=picks, cards=cards, outcomes=outcomes)
        sys.stdout.write(
            json.dumps(
                scorecard,
                indent=2 if args.pretty else None,
                sort_keys=True,
                ensure_ascii=True,
            )
            + "\n"
        )
        return 0
    except Exception as exc:
        sys.stderr.write(
            json.dumps({"error": str(exc)}, sort_keys=True, ensure_ascii=True) + "\n"
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
