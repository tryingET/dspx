# summary: "First-class graduated DSPy 3.5 dspy.ReAct runtime with structured History, typed submit tool, and bounded pure/local tools."
# read_when:
#   - "Building or running DSPy 3.5 ReAct programs, ReAct receipts, or multi-turn ReAct history flows."

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Final, Literal

from dspx.dspy_adapter import build_lm15_receipt_context, resolve_dspy_adapter
from dspx.services.program_react_history import (
    REACT_HISTORY_SCHEMA_VERSION,
    REACT_HISTORY_SERIALIZATION,
    extract_react_trajectory,
    load_react_history,
    save_react_history,
    truncate_react_history,
)
from dspx.services.program_react_tools import (
    BoundedToolSpec,
    ToolBudgetError,
    ToolCallRecord,
    ToolEffectClass,
    ToolPolicyError,
    make_confined_local_read_tool,
    make_inline_lookup_tool,
    resolve_bounded_registry_tools,
    wrap_bounded_react_tools,
)
from dspx.services.program_rlm_history import write_private_json_atomic

REACT_RECEIPT_SCHEMA_VERSION: Final = "dspx-react-run-receipt-v1"
MAX_REACT_ITERS: Final = 20
MAX_REACT_TOOL_CALLS: Final = 64

__all__ = [
    "BoundedToolSpec",
    "MAX_REACT_ITERS",
    "MAX_REACT_TOOL_CALLS",
    "REACT_HISTORY_SCHEMA_VERSION",
    "REACT_HISTORY_SERIALIZATION",
    "REACT_RECEIPT_SCHEMA_VERSION",
    "ReActConfig",
    "ReActRunResult",
    "ToolBudgetError",
    "ToolCallRecord",
    "ToolEffectClass",
    "ToolPolicyError",
    "build_bounded_react",
    "load_react_history",
    "make_confined_local_read_tool",
    "make_inline_lookup_tool",
    "resolve_bounded_registry_tools",
    "run_bounded_react",
    "save_react_history",
]


@dataclass(frozen=True, slots=True)
class ReActConfig:
    """Explicit bounded execution controls for graduated DSPy 3.5 dspy.ReAct."""

    max_iters: int = 5
    max_tool_calls: int = 16
    per_tool_max_calls: int | None = None
    max_tool_output_chars: int = 8_192
    allow_local_read: bool = False
    history_max_messages: int | None = None
    use_native_function_calling: bool = True
    adapter_mode: Literal["xml", "chat", "json"] = "xml"

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_iters, bool)
            or not isinstance(self.max_iters, int)
            or not 1 <= self.max_iters <= MAX_REACT_ITERS
        ):
            raise ValueError(
                f"max_iters must be an int between 1 and {MAX_REACT_ITERS}"
            )
        if (
            isinstance(self.max_tool_calls, bool)
            or not isinstance(self.max_tool_calls, int)
            or not 0 <= self.max_tool_calls <= MAX_REACT_TOOL_CALLS
        ):
            raise ValueError(
                f"max_tool_calls must be an int between 0 and {MAX_REACT_TOOL_CALLS}"
            )
        if self.per_tool_max_calls is not None and (
            isinstance(self.per_tool_max_calls, bool)
            or not isinstance(self.per_tool_max_calls, int)
            or not 1 <= self.per_tool_max_calls <= MAX_REACT_TOOL_CALLS
        ):
            raise ValueError(
                f"per_tool_max_calls must be an int between 1 and {MAX_REACT_TOOL_CALLS}"
            )
        if not isinstance(self.allow_local_read, bool):
            raise ValueError("allow_local_read must be a boolean")
        if not isinstance(self.use_native_function_calling, bool):
            raise ValueError("use_native_function_calling must be a boolean")
        if self.adapter_mode not in {"xml", "chat", "json"}:
            raise ValueError(
                f"adapter_mode must be one of 'xml', 'chat', 'json'; got {self.adapter_mode!r}"
            )
        if self.history_max_messages is not None and (
            isinstance(self.history_max_messages, bool)
            or not isinstance(self.history_max_messages, int)
            or not 1 <= self.history_max_messages <= 256
        ):
            raise ValueError("history_max_messages must be an int between 1 and 256")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_iters": self.max_iters,
            "max_tool_calls": self.max_tool_calls,
            "per_tool_max_calls": self.per_tool_max_calls,
            "max_tool_output_chars": self.max_tool_output_chars,
            "allow_local_read": self.allow_local_read,
            "history_max_messages": self.history_max_messages,
            "use_native_function_calling": self.use_native_function_calling,
            "adapter_mode": self.adapter_mode,
        }


@dataclass(frozen=True, slots=True)
class ReActRunResult:
    """Typed result, structured History, and advisory receipt from graduated dspy.ReAct."""

    prediction: Any
    outputs: dict[str, Any]
    history: Any
    termination_reason: str
    tool_calls: tuple[ToolCallRecord, ...]
    trajectory: list[dict[str, Any]]
    receipt: dict[str, Any]


def _canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_bounded_react(
    signature: Any,
    *,
    config: ReActConfig | None = None,
    tools: Sequence[Any] | None = None,
    _audit_records: list[ToolCallRecord] | None = None,
    _tool_counter: dict[str, int] | None = None,
) -> tuple[Any, list[dict[str, Any]]]:
    """Construct a graduated DSPy 3.5 dspy.ReAct with bounded pure/local tools and typed submit."""

    import dspy

    effective_config = config or ReActConfig()
    records = _audit_records if _audit_records is not None else []
    counter = _tool_counter if _tool_counter is not None else {"total": 0}
    wrapped_tools, tool_descriptors = wrap_bounded_react_tools(
        tools,
        max_tool_calls=effective_config.max_tool_calls,
        per_tool_max_calls=effective_config.per_tool_max_calls,
        max_tool_output_chars=effective_config.max_tool_output_chars,
        allow_local_read=effective_config.allow_local_read,
        audit_records=records,
        counter=counter,
    )
    react = dspy.ReAct(
        signature,
        tools=wrapped_tools,
        max_iters=effective_config.max_iters,
    )
    return react, tool_descriptors


def run_bounded_react(
    signature: Any,
    *,
    inputs: Mapping[str, Any],
    config: ReActConfig | None = None,
    tools: Sequence[Any] | None = None,
    lm: Any | None = None,
    history: Any | None = None,
    history_path: Path | None = None,
    save_history_path: Path | None = None,
    receipt_path: Path | None = None,
) -> ReActRunResult:
    """Run graduated DSPy 3.5 dspy.ReAct with XMLAdapter, JSON History, typed submit, and receipt."""

    import dspy

    if history is not None and history_path is not None:
        raise ValueError("Pass either history or history_path, not both")

    effective_config = config or ReActConfig()
    loaded_history_meta: dict[str, Any] | None = None
    effective_history = history
    if history_path is not None:
        effective_history, loaded_history_meta = load_react_history(Path(history_path))
    if (
        effective_history is not None
        and effective_config.history_max_messages is not None
    ):
        effective_history = truncate_react_history(
            effective_history, effective_config.history_max_messages
        )

    audit_records: list[ToolCallRecord] = []
    tool_counter: dict[str, int] = {"total": 0}
    react, tool_descriptors = build_bounded_react(
        signature,
        config=effective_config,
        tools=tools,
        _audit_records=audit_records,
        _tool_counter=tool_counter,
    )
    adapter = resolve_dspy_adapter(
        effective_config.adapter_mode,
        use_native_function_calling=effective_config.use_native_function_calling,
    )

    call_kwargs: dict[str, Any] = {str(k): v for k, v in inputs.items()}
    if effective_history is not None:
        call_kwargs["history"] = effective_history

    context_kwargs: dict[str, Any] = {"adapter": adapter}
    if lm is not None:
        context_kwargs["lm"] = lm

    with dspy.context(**context_kwargs):
        pred = react(**call_kwargs)

    output_fields = list(react.signature.output_fields)
    outputs = {name: getattr(pred, name, None) for name in output_fields}
    out_history = getattr(pred, "history", dspy.History(messages=[]))
    if effective_config.history_max_messages is not None:
        out_history = truncate_react_history(
            out_history, effective_config.history_max_messages
        )
    termination_reason = str(getattr(pred, "termination_reason", "unknown"))

    saved_history_meta: dict[str, Any] | None = None
    if save_history_path is not None:
        saved_history_meta = save_react_history(out_history, Path(save_history_path))

    trajectory, history_sha = extract_react_trajectory(
        out_history, output_fields=output_fields
    )
    submit_tool = react.tools.get("submit")
    submit_schema = dict(getattr(submit_tool, "args", {}) or {})
    active_lm = lm if lm is not None else getattr(dspy.settings, "lm", None)

    receipt: dict[str, Any] = {
        "schema_version": REACT_RECEIPT_SCHEMA_VERSION,
        "authority_status": "advisory_local_evidence_only",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dspy_version": str(getattr(dspy, "__version__", "unknown")),
        "primitive": "ReAct",
        "termination_reason": termination_reason,
        "submit_tool_schema": submit_schema,
        "config": effective_config.to_dict(),
        "effect_policy": {
            "allow_pure_tools": True,
            "allow_local_read": effective_config.allow_local_read,
            "allow_network": False,
            "allow_filesystem_write": False,
            "allow_subprocess": False,
            "allow_external_authority": False,
        },
        "input_keys": sorted(str(k) for k in inputs),
        "output_keys": output_fields,
        "declared_tools": tool_descriptors,
        "tool_call_counts": dict(tool_counter),
        "tool_audit_records": [rec.to_dict() for rec in audit_records],
        "turn_count": len(trajectory),
        "trajectory": trajectory,
        "trajectory_sha256": _canonical_sha256(trajectory),
        "history_message_count": len(getattr(out_history, "messages", []) or []),
        "history_sha256": history_sha,
        "loaded_history": loaded_history_meta,
        "saved_history": saved_history_meta,
        "lm15_context": build_lm15_receipt_context(lm=active_lm, adapter=adapter),
    }
    if receipt_path is not None:
        write_private_json_atomic(receipt_path, receipt, label="ReAct run receipt")

    return ReActRunResult(
        prediction=pred,
        outputs=outputs,
        history=out_history,
        termination_reason=termination_reason,
        tool_calls=tuple(audit_records),
        trajectory=trajectory,
        receipt=receipt,
    )
