# summary: "Pickle-free JSON dspy.History persistence, restoration, bounding, and secret-free trajectory projection for DSPy 3.5 ReAct."
# read_when:
#   - "Changing ReAct JSON History persistence, SHA-256 verification, ToolCalls restoration, or trajectory summaries."

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Final

from dspx.services.optimize_gepa_state_schema import FORBIDDEN_PICKLE_SUFFIXES
from dspx.services.program_rlm_history import write_private_json_atomic

REACT_HISTORY_SCHEMA_VERSION: Final = "dspx-react-history-v1"
REACT_HISTORY_SERIALIZATION: Final = "json_only_no_pickle"
MAX_REACT_HISTORY_BYTES: Final = 8 * 1024 * 1024
_MAX_HISTORY_MESSAGES: Final = 256

__all__ = [
    "MAX_REACT_HISTORY_BYTES",
    "REACT_HISTORY_SCHEMA_VERSION",
    "REACT_HISTORY_SERIALIZATION",
    "extract_react_trajectory",
    "load_react_history",
    "restore_react_history_messages",
    "save_react_history",
    "truncate_react_history",
]


def _assert_clean_json_path(path: Path, *, label: str) -> Path:
    raw = Path(path).expanduser()
    if raw.suffix.lower() in FORBIDDEN_PICKLE_SUFFIXES:
        raise ValueError(f"{label} must not use a pickle suffix: {raw}")
    for ancestor in (raw, *raw.parents):
        if ancestor.is_symlink():
            raise ValueError(f"{label} contains a symlink: {ancestor}")
    return raw.resolve()


def _messages_sha256(messages: list[dict[str, Any]]) -> str:
    encoded = json.dumps(
        messages, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def restore_react_history_messages(
    messages: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Restore JSON-serialized ToolCalls and Reasoning fields for graduated dspy.ReAct."""

    import dspy

    restored: list[dict[str, Any]] = []
    for raw_msg in messages:
        if not isinstance(raw_msg, Mapping):
            raise ValueError("ReAct history entry must be a JSON object")
        msg = dict(raw_msg)
        raw_tc = msg.get("tool_calls")
        if isinstance(raw_tc, Mapping) and not isinstance(raw_tc, dspy.ToolCalls):
            msg["tool_calls"] = dspy.ToolCalls.model_validate(dict(raw_tc))
        raw_thought = msg.get("next_thought")
        if isinstance(raw_thought, str):
            msg["next_thought"] = dspy.Reasoning(content=raw_thought)
        elif isinstance(raw_thought, Mapping) and isinstance(
            raw_thought.get("content"), str
        ):
            msg["next_thought"] = dspy.Reasoning(content=str(raw_thought["content"]))
        restored.append(msg)
    return restored


def save_react_history(history: Any, path: Path) -> dict[str, Any]:
    """Persist graduated dspy.ReAct History as verified pickle-free JSON (0o600 atomic)."""

    import dspy

    if not isinstance(history, dspy.History):
        raise ValueError("history must be a dspy.History instance")
    dumped = history.model_dump(mode="json")
    messages = dumped.get("messages", [])
    if not isinstance(messages, list):
        raise ValueError("dspy.History dump missing messages list")
    digest = _messages_sha256(messages)
    envelope: dict[str, Any] = {
        "schema_version": REACT_HISTORY_SCHEMA_VERSION,
        "serialization": REACT_HISTORY_SERIALIZATION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "message_count": len(messages),
        "messages_sha256": digest,
        "history": dumped,
    }
    resolved = write_private_json_atomic(path, envelope, label="ReAct history file")
    return {
        "schema_version": REACT_HISTORY_SCHEMA_VERSION,
        "serialization": REACT_HISTORY_SERIALIZATION,
        "path": str(resolved),
        "message_count": len(messages),
        "messages_sha256": digest,
    }


def load_react_history(path: Path) -> tuple[Any, dict[str, Any]]:
    """Load, verify, and restore a pickle-free JSON dspy.History for multi-turn ReAct."""

    import dspy

    resolved = _assert_clean_json_path(path, label="ReAct history file")
    if not resolved.is_file():
        raise FileNotFoundError(f"ReAct history file not found: {resolved}")
    if resolved.stat().st_size > MAX_REACT_HISTORY_BYTES:
        raise ValueError(
            f"ReAct history file exceeds {MAX_REACT_HISTORY_BYTES}-byte limit"
        )
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("ReAct history file is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise ValueError("ReAct history file must contain a JSON object")
    if raw.get("schema_version") != REACT_HISTORY_SCHEMA_VERSION:
        raise ValueError("ReAct history schema_version mismatch")
    if raw.get("serialization") != REACT_HISTORY_SERIALIZATION:
        raise ValueError("ReAct history serialization mode mismatch")
    history_payload = raw.get("history")
    if not isinstance(history_payload, dict) or not isinstance(
        history_payload.get("messages"), list
    ):
        raise ValueError("ReAct history payload missing messages list")
    messages = history_payload["messages"]
    computed_sha = _messages_sha256(messages)
    if raw.get("messages_sha256") != computed_sha:
        raise ValueError("ReAct history messages_sha256 integrity mismatch")
    if raw.get("message_count") != len(messages):
        raise ValueError("ReAct history message_count mismatch")

    validated = dspy.History.model_validate(history_payload)
    restored_msgs = restore_react_history_messages(validated.messages)
    restored = dspy.History(messages=restored_msgs)
    meta = {
        "schema_version": REACT_HISTORY_SCHEMA_VERSION,
        "serialization": REACT_HISTORY_SERIALIZATION,
        "path": str(resolved),
        "message_count": len(restored.messages),
        "messages_sha256": computed_sha,
    }
    return restored, meta


def truncate_react_history(history: Any, max_messages: int) -> Any:
    """Keep only the latest max_messages entries in a dspy.History deterministically."""

    import dspy

    if (
        isinstance(max_messages, bool)
        or not isinstance(max_messages, int)
        or not 1 <= max_messages <= _MAX_HISTORY_MESSAGES
    ):
        raise ValueError(
            f"history_max_messages must be an int between 1 and {_MAX_HISTORY_MESSAGES}"
        )
    messages = list(getattr(history, "messages", []) or [])
    if len(messages) <= max_messages:
        return history
    return dspy.History(messages=messages[-max_messages:])


def extract_react_trajectory(
    history: Any, *, output_fields: list[str]
) -> tuple[list[dict[str, Any]], str]:
    """Project bounded secret-free per-turn ReAct trajectory metadata and history SHA-256."""

    import dspy

    dumped = (
        history.model_dump(mode="json")
        if isinstance(history, dspy.History)
        else {"messages": []}
    )
    raw_messages = dumped.get("messages", [])
    messages = raw_messages if isinstance(raw_messages, list) else []
    history_sha = _messages_sha256(messages)

    turns: list[dict[str, Any]] = []
    output_set = set(output_fields)
    for idx, entry in enumerate(messages):
        if not isinstance(entry, Mapping):
            continue
        thought = entry.get("next_thought")
        thought_text = (
            thought.get("content", "")
            if isinstance(thought, Mapping)
            else (thought if isinstance(thought, str) else "")
        )
        tc_block = entry.get("tool_calls")
        call_names: list[str] = []
        error_count = 0
        result_count = 0
        if isinstance(tc_block, Mapping):
            raw_calls = tc_block.get("tool_calls")
            if isinstance(raw_calls, list):
                for call in raw_calls:
                    if isinstance(call, Mapping) and isinstance(call.get("name"), str):
                        call_names.append(str(call["name"]))
            raw_results = tc_block.get("tool_call_results")
            if isinstance(raw_results, Mapping) and isinstance(
                raw_results.get("tool_call_results"), list
            ):
                for res in raw_results["tool_call_results"]:
                    if isinstance(res, Mapping):
                        result_count += 1
                        if res.get("is_error") is True:
                            error_count += 1
        submitted_fields = sorted(k for k in entry if k in output_set)
        turns.append(
            {
                "turn_index": idx,
                "has_next_thought": bool(thought_text),
                "next_thought_chars": len(thought_text),
                "tool_call_names": call_names,
                "tool_result_count": result_count,
                "tool_error_count": error_count,
                "submitted_fields": submitted_fields,
            }
        )
    return turns, history_sha
