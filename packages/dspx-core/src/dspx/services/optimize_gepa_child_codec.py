# summary: "Serializes, validates, and reconstructs GEPA subprocess requests and typed errors."
# read_when:
#   - "Changing GEPA child-process request schema, search-config serialization, or error reconstruction."

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from dspx.services.gepa_proposal_policy import GEPAProposalConfig
from dspx.services.gepa_search_policy import GEPASearchConfig

CHILD_REQUEST_SCHEMA = "dspx-gepa-optimize-child-request-v2"
CHILD_RESULT_SCHEMA = "dspx-gepa-optimize-child-result-v1"
CHILD_MAX_STDIN_BYTES = 1024 * 1024
CHILD_MAX_ERROR_MESSAGE_CHARS = 4000

_REQUEST_KEYS = frozenset(
    {
        "schema_version",
        "program_path",
        "train_path",
        "out_dir",
        "input_keys",
        "output_keys",
        "val_path",
        "student_provider",
        "reflection_provider",
        "auto",
        "max_metric_calls",
        "max_full_evals",
        "metric",
        "output_weights",
        "seed",
        "nrows",
        "num_threads",
        "proposal_config",
        "search_config",
    }
)
_PROPOSAL_CONFIG_KEYS = frozenset(
    {
        "sampling",
        "proposal_n",
        "proposal_p",
        "selection",
        "top_k",
        "acceptance",
    }
)


def build_gepa_child_request(
    *,
    program_path: Path,
    train_path: Path,
    out_dir: Path,
    input_keys: list[str] | None,
    output_keys: list[str] | None,
    val_path: Path | None,
    student_provider: str | None,
    reflection_provider: str | None,
    auto: str | None,
    max_metric_calls: int | None,
    max_full_evals: int | None,
    metric: str,
    output_weights: dict[str, float] | None,
    seed: int,
    nrows: int | None,
    num_threads: int,
    proposal_config: GEPAProposalConfig,
    search_config: GEPASearchConfig | None = None,
) -> dict[str, Any]:
    effective_search = search_config or GEPASearchConfig()
    return {
        "schema_version": CHILD_REQUEST_SCHEMA,
        "program_path": str(program_path),
        "train_path": str(train_path),
        "out_dir": str(out_dir),
        "input_keys": list(input_keys) if input_keys is not None else None,
        "output_keys": list(output_keys) if output_keys is not None else None,
        "val_path": str(val_path) if val_path is not None else None,
        "student_provider": student_provider,
        "reflection_provider": reflection_provider,
        "auto": auto,
        "max_metric_calls": max_metric_calls,
        "max_full_evals": max_full_evals,
        "metric": metric,
        "output_weights": (
            {str(k): float(v) for k, v in output_weights.items()}
            if output_weights is not None
            else None
        ),
        "seed": seed,
        "nrows": nrows,
        "num_threads": num_threads,
        "proposal_config": {
            "sampling": proposal_config.sampling,
            "proposal_n": proposal_config.proposal_n,
            "proposal_p": proposal_config.proposal_p,
            "selection": proposal_config.selection,
            "top_k": proposal_config.top_k,
            "acceptance": proposal_config.acceptance,
        },
        "search_config": effective_search.to_dict(),
    }


def decode_gepa_child_request(raw: bytes) -> dict[str, Any]:
    if len(raw) > CHILD_MAX_STDIN_BYTES:
        raise ValueError("GEPA optimizer child request exceeds size limit")
    payload = json.loads(raw.decode("utf-8"))
    if (
        not isinstance(payload, dict)
        or set(payload) != _REQUEST_KEYS
        or payload["schema_version"] != CHILD_REQUEST_SCHEMA
        or not isinstance(payload["proposal_config"], dict)
        or set(payload["proposal_config"]) != _PROPOSAL_CONFIG_KEYS
    ):
        raise ValueError("GEPA optimizer child request shape drifted")
    # Validate search_config shape immediately on decode.
    GEPASearchConfig.from_dict(payload["search_config"])
    return cast(dict[str, Any], payload)


def serialize_child_error(exc: Exception) -> dict[str, Any]:
    message = str(exc)
    if (
        isinstance(exc, KeyError)
        and len(exc.args) == 1
        and isinstance(exc.args[0], str)
    ):
        message = exc.args[0]
    payload: dict[str, Any] = {
        "type": type(exc).__name__,
        "message": message[:CHILD_MAX_ERROR_MESSAGE_CHARS],
    }
    for attr in ("code", "model", "provider"):
        value = getattr(exc, attr, None)
        if isinstance(value, str):
            payload[attr] = value[:256]
    return payload


def reconstruct_child_error(error: Mapping[str, Any]) -> Exception:
    error_type = str(error.get("type") or "RuntimeError")
    message = str(error.get("message") or "GEPA optimizer child failed")

    if error_type == "ValueError":
        return ValueError(message)
    if error_type == "KeyError":
        return KeyError(message)
    if error_type == "FileNotFoundError":
        return FileNotFoundError(message)
    if error_type == "GEPAStateError":
        from dspx.services.optimize_gepa_state_schema import GEPAStateError

        return GEPAStateError(message)
    if error_type == "ProviderSelectionRequiredError":
        from dspx.provider_registry import ProviderSelectionRequiredError

        return ProviderSelectionRequiredError(message)
    if error_type == "UnsupportedProviderError":
        from dspx.provider_registry import UnsupportedProviderError

        return UnsupportedProviderError(message)
    if error_type == "UnknownProviderError":
        from dspx.provider_registry import UnknownProviderError

        return UnknownProviderError(message)
    if error_type == "PermissionError":
        return PermissionError(message)
    if error_type in {"LMTransportError", "TransportError"}:
        from dspy.lm15 import TransportError

        return TransportError(
            message,
            code=str(error.get("code") or "effect_indeterminate"),
            provider=str(error.get("provider") or "unknown"),
        )
    if error_type in {"LMUnsupportedFeatureError", "UnsupportedFeatureError"}:
        from dspy.lm15 import UnsupportedFeatureError

        return UnsupportedFeatureError(message)
    return RuntimeError(message)


def gepa_result_kwargs_from_child_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a GEPA child-process ok result dict into GEPAResult constructor kwargs."""

    def _opt_dict(key: str) -> dict[str, object] | None:
        val = raw.get(key)
        return dict(val) if isinstance(val, dict) else None

    return {
        "out_dir": Path(str(raw["out_dir"])),
        "input_keys": [str(k) for k in raw["input_keys"]],
        "output_keys": [str(k) for k in raw["output_keys"]],
        "chosen_output_keys": [str(k) for k in raw["chosen_output_keys"]],
        "metric": str(raw["metric"]),
        "output_weights": {str(k): float(v) for k, v in raw["output_weights"].items()},
        "student_provider": str(raw["student_provider"]),
        "reflection_provider": str(raw["reflection_provider"]),
        "proposal_config": _opt_dict("proposal_config"),
        "run_stats": _opt_dict("run_stats"),
        "search_config": _opt_dict("search_config"),
        "checkpoint_receipt": _opt_dict("checkpoint_receipt"),
    }
