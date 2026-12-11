# summary: "Pickle-free JSON History persistence, private atomic JSON I/O, and history bounding for DSPy 3.5 RLM."
# read_when:
#   - "Changing RLM JSON History persistence, SHA-256 verification, or history_processor bounding."

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from dspx.services.optimize_gepa_state_schema import FORBIDDEN_PICKLE_SUFFIXES
from dspx.services.program_snapshot_safety import write_private_bytes_exclusive

RLM_HISTORY_SCHEMA_VERSION = "dspx-rlm-history-v1"
RLM_HISTORY_SERIALIZATION = "json_only_no_pickle"
MAX_RLM_HISTORY_BYTES = 8 * 1024 * 1024
_MAX_HISTORY_MESSAGES = 256

__all__ = [
    "MAX_RLM_HISTORY_BYTES",
    "RLM_HISTORY_SCHEMA_VERSION",
    "RLM_HISTORY_SERIALIZATION",
    "build_bounded_history_processor",
    "load_rlm_history",
    "save_rlm_history",
    "write_private_json_atomic",
]


def _assert_clean_json_path(path: Path, *, label: str) -> Path:
    raw = Path(path).expanduser()
    if raw.suffix.lower() in FORBIDDEN_PICKLE_SUFFIXES:
        raise ValueError(f"{label} must not use a pickle suffix: {raw}")
    for ancestor in (raw, *raw.parents):
        if ancestor.is_symlink():
            raise ValueError(f"{label} contains a symlink: {ancestor}")
    return raw.resolve()


def write_private_json_atomic(
    path: Path, payload: Mapping[str, Any], *, label: str
) -> Path:
    """Atomically write a bounded JSON object with 0o600 private permissions."""

    resolved = _assert_clean_json_path(path, label=label)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if resolved.exists() and not resolved.is_file():
        raise ValueError(f"{label} target is not a regular file: {resolved}")
    encoded = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    if len(encoded) > MAX_RLM_HISTORY_BYTES:
        raise ValueError(f"{label} exceeds {MAX_RLM_HISTORY_BYTES}-byte limit")
    tmp = resolved.with_name(f".{resolved.name}.{os.getpid()}.tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    try:
        write_private_bytes_exclusive(tmp, encoded)
        os.replace(tmp, resolved)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return resolved


def save_rlm_history(history: Any, path: Path) -> dict[str, Any]:
    """Persist dspy.History as verified pickle-free JSON (never restores interpreter state)."""

    import dspy

    if not isinstance(history, dspy.History):
        raise ValueError("history must be a dspy.History instance")
    dumped = history.model_dump(mode="json")
    messages = dumped.get("messages", [])
    messages_sha = hashlib.sha256(
        json.dumps(
            messages, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    envelope: dict[str, Any] = {
        "schema_version": RLM_HISTORY_SCHEMA_VERSION,
        "serialization": RLM_HISTORY_SERIALIZATION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "restores_interpreter_variables": False,
        "message_count": len(messages),
        "messages_sha256": messages_sha,
        "history": dumped,
    }
    write_private_json_atomic(path, envelope, label="RLM history file")
    return {
        "schema_version": RLM_HISTORY_SCHEMA_VERSION,
        "serialization": RLM_HISTORY_SERIALIZATION,
        "path": str(Path(path).expanduser().resolve()),
        "message_count": len(messages),
        "messages_sha256": messages_sha,
        "restores_interpreter_variables": False,
    }


def load_rlm_history(path: Path) -> tuple[Any, dict[str, Any]]:
    """Load and verify a pickle-free JSON dspy.History file for subsequent RLM turns."""

    import dspy
    from dspy.primitives.repl_types import restore_repl_events

    resolved = _assert_clean_json_path(path, label="RLM history file")
    if not resolved.is_file():
        raise FileNotFoundError(f"RLM history file not found: {resolved}")
    if resolved.stat().st_size > MAX_RLM_HISTORY_BYTES:
        raise ValueError(f"RLM history file exceeds {MAX_RLM_HISTORY_BYTES}-byte limit")
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("RLM history file is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise ValueError("RLM history file must contain a JSON object")
    if raw.get("schema_version") != RLM_HISTORY_SCHEMA_VERSION:
        raise ValueError("RLM history schema_version mismatch")
    if raw.get("serialization") != RLM_HISTORY_SERIALIZATION:
        raise ValueError("RLM history serialization mode mismatch")
    if raw.get("restores_interpreter_variables") is not False:
        raise ValueError(
            "RLM history must declare restores_interpreter_variables=False"
        )
    history_payload = raw.get("history")
    if not isinstance(history_payload, dict) or not isinstance(
        history_payload.get("messages"), list
    ):
        raise ValueError("RLM history payload missing messages list")
    messages = history_payload["messages"]
    computed_sha = hashlib.sha256(
        json.dumps(
            messages, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    if raw.get("messages_sha256") != computed_sha:
        raise ValueError("RLM history messages_sha256 integrity mismatch")
    if raw.get("message_count") != len(messages):
        raise ValueError("RLM history message_count mismatch")

    validated = dspy.History.model_validate(history_payload)
    restored = dspy.History(messages=restore_repl_events(validated.messages))
    meta = {
        "schema_version": RLM_HISTORY_SCHEMA_VERSION,
        "path": str(resolved),
        "message_count": len(restored.messages),
        "messages_sha256": computed_sha,
        "restores_interpreter_variables": False,
    }
    return restored, meta


def build_bounded_history_processor(max_messages: int) -> Callable[[Any], Any]:
    """Build a deterministic history_processor keeping the latest max_messages entries."""

    if type(max_messages) is not int or not 1 <= max_messages <= _MAX_HISTORY_MESSAGES:
        raise ValueError(
            f"max_messages must be an integer between 1 and {_MAX_HISTORY_MESSAGES}"
        )

    def _processor(history: Any) -> Any:
        import dspy

        messages = list(getattr(history, "messages", []) or [])
        if len(messages) <= max_messages:
            return history
        return dspy.History(messages=messages[-max_messages:])

    return _processor
