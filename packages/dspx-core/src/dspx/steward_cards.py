# summary: "Bounded stdin/stdout JSON CLI for typed VectorDecisionCard and CompassDecisionCard generation."
# read_when:
#   - "Changing decision-card/1 generation, recorded fixtures, stub handling, or loopback provider calls."

"""Bounded JSON stdin/stdout generator for Steward decision-card/1 objects (AK10099).

Architecture boundary:
  - DSPx owns typed decision-card generation behind a bounded stdin/stdout JSON contract.
  - Zero cross-repo imports from agent-kernel; zero cloud fallback.
  - Modes:
      * fixture (default): deterministic recorded fixture, explicitly labeled
        is_live_prediction=False (never presented as a live model prediction).
      * stub: DSPx stub echo mode; explicitly refused as a live prediction and
        emits a non-predictive error envelope (never masquerades as decision-card/1).
      * loopback: explicit loopback-only HTTP provider (127.0.0.1 / ::1 / localhost),
        no proxies, no redirects, bounded response, strict decision-card/1 validation.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import sys
from typing import Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

SCHEMA_VERSION = "decision-card/1"
GENERATOR_VERSION = "dspx-steward-card/1"
ALLOWED_FRAMEWORKS = frozenset({"vector", "compass"})
ALLOWED_REVERSIBILITY = frozenset({"two_way", "one_way", "reversible_with_cost"})
MAX_STDIN_BYTES = 65_536
MAX_STDOUT_BYTES = 65_536
MAX_PROVIDER_RESPONSE_BYTES = 65_536
MAX_SHORT_TEXT = 200
MAX_LONG_TEXT = 500


@dataclass(frozen=True, slots=True)
class DecisionOption:
    id: str
    label: str
    reversibility: str
    order_1: str
    order_2: str
    order_3: str
    sacrifices: str = ""

    def to_dict(self) -> dict[str, str]:
        data = {
            "id": self.id,
            "label": self.label,
            "reversibility": self.reversibility,
            "order_1": self.order_1,
            "order_2": self.order_2,
            "order_3": self.order_3,
        }
        if self.sacrifices:
            data["sacrifices"] = self.sacrifices
        return data


@dataclass(frozen=True, slots=True)
class VectorDecisionCard:
    target_id: str
    recommended: str
    cheapest_probe: str
    reversal_condition: str
    unknowns: tuple[str, ...]
    options: tuple[DecisionOption, ...]
    provenance: dict[str, Any]

    def to_decision_card(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "target_id": self.target_id,
            "generated_by": "vector",
            "generator_version": GENERATOR_VERSION,
            "recommended": self.recommended,
            "cheapest_probe": self.cheapest_probe,
            "reversal_condition": self.reversal_condition,
            "unknowns": list(self.unknowns),
            "options": [opt.to_dict() for opt in self.options],
            "provenance": dict(self.provenance),
        }


@dataclass(frozen=True, slots=True)
class CompassDecisionCard:
    target_id: str
    recommended: str
    cheapest_probe: str
    reversal_condition: str
    unknowns: tuple[str, ...]
    falsifying_checks: tuple[str, ...]
    options: tuple[DecisionOption, ...]
    provenance: dict[str, Any]

    def to_decision_card(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "target_id": self.target_id,
            "generated_by": "compass",
            "generator_version": GENERATOR_VERSION,
            "recommended": self.recommended,
            "cheapest_probe": self.cheapest_probe,
            "reversal_condition": self.reversal_condition,
            "unknowns": list(self.unknowns),
            "falsifying_checks": list(self.falsifying_checks),
            "options": [opt.to_dict() for opt in self.options],
            "provenance": dict(self.provenance),
        }


def compute_card_digest(card: dict[str, Any]) -> str:
    """Canonical SHA-256 hex digest of a validated decision-card/1 payload."""
    canonical = json.dumps(
        card, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _require_bounded_str(val: Any, name: str, max_len: int) -> str:
    if not isinstance(val, str):
        raise ValueError(f"{name} must be a string")
    text = val.strip()
    if not text:
        raise ValueError(f"{name} must be non-empty")
    if len(text) > max_len:
        raise ValueError(f"{name} exceeds max length {max_len}")
    return text


def validate_decision_card(
    card: Any,
    *,
    expected_target_id: str | None = None,
    expected_framework: str | None = None,
) -> dict[str, Any]:
    """Strictly validate a decision-card/1 object."""
    if not isinstance(card, dict):
        raise ValueError("card must be a JSON object")
    if card.get("schema") != SCHEMA_VERSION:
        raise ValueError(f"schema must be '{SCHEMA_VERSION}'")

    target_id = _require_bounded_str(card.get("target_id"), "target_id", 128)
    if expected_target_id is not None and target_id != expected_target_id:
        raise ValueError(
            f"target_id mismatch: expected '{expected_target_id}', got '{target_id}'"
        )

    generated_by = _require_bounded_str(card.get("generated_by"), "generated_by", 32)
    if generated_by not in ALLOWED_FRAMEWORKS:
        raise ValueError(f"generated_by must be one of {sorted(ALLOWED_FRAMEWORKS)}")
    if expected_framework is not None and generated_by != expected_framework:
        raise ValueError(
            f"generated_by mismatch: expected '{expected_framework}', got '{generated_by}'"
        )

    reversal_condition = _require_bounded_str(
        card.get("reversal_condition"), "reversal_condition", MAX_LONG_TEXT
    )
    raw_options = card.get("options")
    if not isinstance(raw_options, list) or not (2 <= len(raw_options) <= 6):
        raise ValueError("options must be a list of 2..6 objects")

    seen_ids: set[str] = set()
    clean_options: list[dict[str, str]] = []
    for idx, opt in enumerate(raw_options):
        if not isinstance(opt, dict):
            raise ValueError(f"options[{idx}] must be an object")
        oid = _require_bounded_str(opt.get("id"), f"options[{idx}].id", 16)
        if oid in seen_ids:
            raise ValueError(f"duplicate option id '{oid}'")
        seen_ids.add(oid)
        reversibility = _require_bounded_str(
            opt.get("reversibility"), f"options[{idx}].reversibility", 64
        )
        clean_opt = {
            "id": oid,
            "label": _require_bounded_str(
                opt.get("label"), f"options[{idx}].label", MAX_SHORT_TEXT
            ),
            "reversibility": reversibility,
            **{
                k: _require_bounded_str(
                    opt.get(k), f"options[{idx}].{k}", MAX_LONG_TEXT
                )
                for k in ("order_1", "order_2", "order_3")
            },
        }
        if opt.get("sacrifices") is not None and str(opt.get("sacrifices")).strip():
            clean_opt["sacrifices"] = _require_bounded_str(
                opt.get("sacrifices"), f"options[{idx}].sacrifices", MAX_LONG_TEXT
            )
        clean_options.append(clean_opt)

    recommended = _require_bounded_str(card.get("recommended"), "recommended", 16)
    if recommended not in seen_ids:
        raise ValueError(f"recommended option '{recommended}' not present in options")

    result: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "target_id": target_id,
        "generated_by": generated_by,
        "generator_version": _require_bounded_str(
            card.get("generator_version", GENERATOR_VERSION), "generator_version", 64
        ),
        "recommended": recommended,
        "reversal_condition": reversal_condition,
        "options": clean_options,
    }
    if (
        card.get("cheapest_probe") is not None
        and str(card.get("cheapest_probe")).strip()
    ):
        result["cheapest_probe"] = _require_bounded_str(
            card.get("cheapest_probe"), "cheapest_probe", MAX_LONG_TEXT
        )
    for field_name in ("unknowns", "falsifying_checks"):
        if card.get(field_name) is not None:
            raw_items = card[field_name]
            if not isinstance(raw_items, list) or len(raw_items) > 12:
                raise ValueError(f"{field_name} must be a list of at most 12 strings")
            result[field_name] = [
                _require_bounded_str(item, f"{field_name}[]", 300) for item in raw_items
            ]
    if isinstance(card.get("provenance"), dict):
        result["provenance"] = card["provenance"]
    return result


def build_recorded_fixture_card(req: dict[str, Any]) -> dict[str, Any]:
    """Build a deterministic recorded-fixture decision-card/1 (explicitly non-live)."""
    target_id = _require_bounded_str(req.get("target_id"), "target_id", 128)
    framework = _require_bounded_str(req.get("framework"), "framework", 32)
    if framework not in ALLOWED_FRAMEWORKS:
        raise ValueError(f"unsupported framework '{framework}'")
    title = str(req.get("title") or target_id).strip()[:160] or target_id
    repo = str(req.get("repo") or "scoped-repo").strip()[:80] or "scoped-repo"

    provenance = {
        "mode": "recorded_fixture",
        "fixture_id": f"steward-fixture-{framework}-v1",
        "is_live_prediction": False,
        "notice": "Deterministic recorded fixture for offline/workbench testing; not a live LLM prediction.",
    }
    if framework == "vector":
        card_obj: VectorDecisionCard | CompassDecisionCard = VectorDecisionCard(
            target_id=target_id,
            recommended="B",
            cheapest_probe=f"Run a read-only dry check on {repo} for {target_id} before committing state.",
            reversal_condition="If the bounded probe surfaces unexpected blast radius or scope drift, revert to C.",
            unknowns=(
                f"Live runtime load in {repo} when {target_id} executes",
                "Downstream owner readback latency",
            ),
            options=(
                DecisionOption(
                    id="A",
                    label=f"Immediate full execution of {title[:64]}",
                    reversibility="one_way",
                    order_1="Clears queue item immediately with single handoff.",
                    order_2="Higher blast radius if assumptions on owner state are stale.",
                    order_3="Requires manual rollback if downstream invariants break.",
                    sacrifices="Safety margin of a reversible dry probe.",
                ),
                DecisionOption(
                    id="B",
                    label=f"Bounded reversible probe for {title[:64]}",
                    reversibility="two_way",
                    order_1="Validates owner invariants with zero live mutation first.",
                    order_2="Produces receipt-backed evidence before final commit.",
                    order_3="Establishes reusable verification pattern across repos.",
                    sacrifices="One extra verification round-trip.",
                ),
                DecisionOption(
                    id="C",
                    label="Defer with explicit owner check-in",
                    reversibility="two_way",
                    order_1="Preserves current stability while clarifying missing facts.",
                    order_2="Keeps item visible in steward attention queue until review date.",
                    order_3="Avoids premature commitment under high uncertainty.",
                    sacrifices="Delays resolution until next review window.",
                ),
            ),
            provenance=provenance,
        )
    else:
        card_obj = CompassDecisionCard(
            target_id=target_id,
            recommended="B",
            cheapest_probe=f"Collect one falsifying check receipt from {repo} for {target_id}.",
            reversal_condition="Reverse from B to A if falsifying check proves zero ambiguity; reverse to C if owner constraint fails.",
            unknowns=(
                f"Whether owner-side preconditions in {repo} changed since snapshot",
                "Hidden coupling to concurrent repo work",
            ),
            falsifying_checks=(
                f"Confirm canonical state of {target_id} matches brief snapshot without truncation.",
                f"Verify rollback path in {repo} is two-way before authorizing.",
            ),
            options=(
                DecisionOption(
                    id="A",
                    label="Commit now under current evidence",
                    reversibility="one_way",
                    order_1="Resolves decision immediately using existing evidence.",
                    order_2="Exposes downstream consumers if unverified assumptions fail.",
                    order_3="Harder to unwind once dependent tasks start.",
                    sacrifices="Explicit falsification before commitment.",
                ),
                DecisionOption(
                    id="B",
                    label="Conditional go with falsifying check",
                    reversibility="two_way",
                    order_1="Tests the highest-risk assumption first at low cost.",
                    order_2="Converts uncertainty into a crisp pass/fail receipt.",
                    order_3="Keeps authority boundary intact without stalling progress.",
                    sacrifices="Small upfront verification effort.",
                ),
                DecisionOption(
                    id="C",
                    label="Hold pending stronger owner evidence",
                    reversibility="two_way",
                    order_1="Prevents premature action while unknowns remain dominant.",
                    order_2="Shifts burden to owner to supply missing proof.",
                    order_3="Risk of queue aging if no explicit review deadline is set.",
                    sacrifices="Immediate throughput on this item.",
                ),
            ),
            provenance=provenance,
        )
    return validate_decision_card(
        card_obj.to_decision_card(),
        expected_target_id=target_id,
        expected_framework=framework,
    )


def _assert_loopback_url(url: str) -> str:
    parsed = urllib_parse.urlsplit(url)
    if parsed.scheme != "http":
        raise ValueError("loopback provider URL must use http:// scheme")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("loopback provider URL missing host")
    if host != "localhost":
        try:
            addr = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ValueError(f"non-loopback provider host refused: {host}") from exc
        if not addr.is_loopback:
            raise ValueError(f"non-loopback provider IP refused: {host}")
    if parsed.username or parsed.password:
        raise ValueError("loopback provider URL must not contain credentials")
    return url


class _NoRedirectHandler(urllib_request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        raise urllib_error.HTTPError(
            req.full_url, code, "redirects refused for loopback provider", headers, fp
        )


def invoke_loopback_provider(
    req: dict[str, Any], *, provider_url: str, timeout: float = 10.0
) -> dict[str, Any]:
    """Call an explicitly configured loopback HTTP provider with zero cloud fallback."""
    url = _assert_loopback_url(provider_url)
    target_id = _require_bounded_str(req.get("target_id"), "target_id", 128)
    framework = _require_bounded_str(req.get("framework"), "framework", 32)
    if framework not in ALLOWED_FRAMEWORKS:
        raise ValueError(f"unsupported framework '{framework}'")

    payload = json.dumps(req, sort_keys=True).encode("utf-8")
    if len(payload) > MAX_STDIN_BYTES:
        raise ValueError("request exceeds size bound")

    http_req = urllib_request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    opener = urllib_request.build_opener(
        urllib_request.ProxyHandler({}), _NoRedirectHandler()
    )
    with opener.open(http_req, timeout=timeout) as resp:
        raw = resp.read(MAX_PROVIDER_RESPONSE_BYTES + 1)
    if len(raw) > MAX_PROVIDER_RESPONSE_BYTES:
        raise ValueError("loopback provider response exceeds size bound")
    parsed = json.loads(raw.decode("utf-8"))
    if isinstance(parsed, dict):
        parsed.setdefault(
            "provenance",
            {
                "mode": "loopback_provider",
                "provider_url": url,
                "is_live_prediction": True,
            },
        )
    return validate_decision_card(
        parsed, expected_target_id=target_id, expected_framework=framework
    )


def generate_card_from_request(
    req: dict[str, Any],
    *,
    mode: str = "fixture",
    provider_url: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Dispatch card generation strictly according to mode with zero cloud fallback."""
    if not isinstance(req, dict):
        raise ValueError("request must be a JSON object")
    if mode == "fixture":
        return build_recorded_fixture_card(req)
    if mode == "stub":
        raise ValueError(
            "stub_non_predictive_refused: DSPx stub only echoes input and must never be presented as live decision-card/1 predictions; use --mode fixture for recorded fixtures or --mode loopback with --provider-url"
        )
    if mode == "loopback":
        if not provider_url:
            raise ValueError(
                "--provider-url is required for --mode loopback (no cloud fallback)"
            )
        return invoke_loopback_provider(req, provider_url=provider_url, timeout=timeout)
    raise ValueError(f"unsupported mode '{mode}'")


def _read_bounded_stdin() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
    if len(raw) > MAX_STDIN_BYTES:
        raise ValueError(f"stdin payload exceeds {MAX_STDIN_BYTES} bytes")
    if not raw.strip():
        raise ValueError("stdin payload is empty")
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("stdin JSON must be an object")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bounded stdin/stdout JSON CLI for Steward decision-card/1"
    )
    parser.add_argument(
        "--mode", choices=["fixture", "stub", "loopback"], default="fixture"
    )
    parser.add_argument(
        "--provider-url",
        help="Explicit loopback http://127.0.0.1:... provider URL (loopback mode only)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Loopback provider timeout in seconds",
    )
    args = parser.parse_args(argv)

    try:
        req = _read_bounded_stdin()
        card = generate_card_from_request(
            req,
            mode=args.mode,
            provider_url=args.provider_url,
            timeout=args.timeout,
        )
        out = json.dumps(card, sort_keys=True, ensure_ascii=True)
        if len(out.encode("utf-8")) > MAX_STDOUT_BYTES:
            raise ValueError(f"stdout payload exceeds {MAX_STDOUT_BYTES} bytes")
        sys.stdout.write(out + "\n")
        return 0
    except Exception as exc:
        err = json.dumps(
            {
                "error": str(exc),
                "mode": args.mode,
                "is_live_prediction": False,
            },
            sort_keys=True,
            ensure_ascii=True,
        )
        sys.stderr.write(err + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
