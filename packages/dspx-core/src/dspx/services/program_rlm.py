# summary: "First-class bounded DSPy 3.5 dspy.RLM runtime with zero-ambient sandbox, History persistence, and image cropping."
# read_when:
#   - "Building or running DSPy 3.5 RLM programs, RLM receipts, or multi-turn RLM history flows."

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from dspx.image_admission import CEILINGS, require
from dspx.services.program_rlm_support import (
    RLMConfig,
    RLMImageCommitment,
    RLM_HISTORY_SCHEMA_VERSION,
    RLM_HISTORY_SERIALIZATION,
    SandboxPosture,
    admit_rlm_image,
    build_bounded_history_processor,
    build_rlm_image_crop_tool,
    build_zero_ambient_python_interpreter_factory,
    crop_admitted_image,
    load_rlm_history,
    resolve_interpreter_factory,
    save_rlm_history,
    write_private_json_atomic,
)

RLM_RECEIPT_SCHEMA_VERSION = "dspx-rlm-run-receipt-v1"

__all__ = [
    "RLMConfig",
    "RLMImageCommitment",
    "RLMRunResult",
    "RLM_HISTORY_SCHEMA_VERSION",
    "RLM_HISTORY_SERIALIZATION",
    "RLM_RECEIPT_SCHEMA_VERSION",
    "admit_rlm_image",
    "build_bounded_history_processor",
    "build_bounded_rlm",
    "build_zero_ambient_python_interpreter_factory",
    "crop_admitted_image",
    "load_rlm_history",
    "run_bounded_rlm",
    "save_rlm_history",
]


@dataclass(frozen=True)
class RLMRunResult:
    """Result and advisory custody receipt from a bounded DSPy 3.5 RLM execution."""

    prediction: Any
    outputs: dict[str, Any]
    history: Any
    trajectory: list[dict[str, Any]]
    final_reasoning: str | None
    receipt: dict[str, Any]


def _wrap_bounded_tools(
    tools: Sequence[Any] | None,
    *,
    max_tool_calls: int,
    counter: dict[str, int],
) -> list[Any]:
    import dspy

    if not tools:
        return []
    wrapped: list[Any] = []
    for tool in tools:
        dspy_tool = tool if isinstance(tool, dspy.Tool) else dspy.Tool(tool)
        original_fn = dspy_tool.func
        tool_name = str(dspy_tool.name)

        def _make_guarded(fn: Callable[..., Any], name: str) -> Callable[..., Any]:
            def _guarded(*args: Any, **kwargs: Any) -> Any:
                total = counter.get("total", 0)
                if total >= max_tool_calls:
                    raise RuntimeError(
                        f"RLM tool call budget exceeded ({max_tool_calls}) on tool '{name}'"
                    )
                counter["total"] = total + 1
                counter[name] = counter.get(name, 0) + 1
                return fn(*args, **kwargs)

            return _guarded

        wrapped.append(
            dspy.Tool(
                _make_guarded(original_fn, tool_name),
                name=tool_name,
                desc=dspy_tool.desc,
                args=dspy_tool.args,
                arg_types=dspy_tool.arg_types,
            )
        )
    return wrapped


def _admit_rlm_inputs(
    inputs: Mapping[str, Any],
) -> tuple[dict[str, Any], list[Any], list[RLMImageCommitment]]:
    import dspy
    from PIL import Image as PILImage

    sanitized: dict[str, Any] = {}
    admitted_images: list[Any] = []
    commitments: list[RLMImageCommitment] = []

    def _admit_value(value: Any) -> Any:
        if isinstance(value, (dspy.Image, PILImage.Image)):
            require(
                len(admitted_images) < CEILINGS["max_source_images"], "image_budget"
            )
            img, commitment = admit_rlm_image(value)
            admitted_images.append(img)
            commitments.append(commitment)
            return img
        if isinstance(value, list):
            return [_admit_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(_admit_value(item) for item in value)
        if isinstance(value, Mapping):
            return {str(k): _admit_value(v) for k, v in value.items()}
        return value

    for key, value in inputs.items():
        sanitized[str(key)] = _admit_value(value)
    return sanitized, admitted_images, commitments


def _canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_bounded_rlm(
    signature: Any,
    *,
    config: RLMConfig | None = None,
    tools: Sequence[Any] | None = None,
    sub_lm: Any | None = None,
    interpreter_factory: Callable[[], Any] | None = None,
    history_processor: Callable[[Any], Any] | None = None,
    _tool_counter: dict[str, int] | None = None,
) -> tuple[Any, SandboxPosture]:
    """Construct a bounded DSPy 3.5 dspy.RLM with explicit zero-ambient sandbox policy."""

    import dspy

    effective_config = config or RLMConfig()
    checked_factory, posture = resolve_interpreter_factory(
        interpreter_factory=interpreter_factory,
        allow_image_cropping=effective_config.allow_image_cropping,
        allow_unsandboxed_local_interpreter=(
            effective_config.allow_unsandboxed_local_interpreter
        ),
    )
    counter = _tool_counter if _tool_counter is not None else {"total": 0}
    bounded_tools = _wrap_bounded_tools(
        tools, max_tool_calls=effective_config.max_tool_calls, counter=counter
    )

    effective_processor = history_processor
    if (
        effective_processor is None
        and effective_config.history_max_messages is not None
    ):
        effective_processor = build_bounded_history_processor(
            effective_config.history_max_messages
        )

    rlm = dspy.RLM(
        signature,
        max_iters=effective_config.max_iters,
        max_llm_calls=effective_config.max_llm_calls,
        max_output_chars=effective_config.max_output_chars,
        verbose=False,
        tools=bounded_tools or None,
        sub_lm=sub_lm,
        interpreter_factory=checked_factory,
        history_processor=effective_processor,
    )
    return rlm, posture


def run_bounded_rlm(
    signature: Any,
    *,
    inputs: Mapping[str, Any],
    config: RLMConfig | None = None,
    tools: Sequence[Any] | None = None,
    lm: Any | None = None,
    sub_lm: Any | None = None,
    history: Any | None = None,
    history_path: Path | None = None,
    save_history_path: Path | None = None,
    receipt_path: Path | None = None,
    interpreter_factory: Callable[[], Any] | None = None,
    history_processor: Callable[[Any], Any] | None = None,
) -> RLMRunResult:
    """Execute a bounded DSPy 3.5 RLM run with image admission, JSON History, and receipt custody."""

    import dspy

    if history is not None and history_path is not None:
        raise ValueError("Pass either history or history_path, not both")

    effective_config = config or RLMConfig()
    loaded_history_meta: dict[str, Any] | None = None
    effective_history = history
    if history_path is not None:
        effective_history, loaded_history_meta = load_rlm_history(Path(history_path))

    sanitized_inputs, admitted_images, image_commitments = _admit_rlm_inputs(inputs)
    recorded_crops: list[dict[str, object]] = []
    all_tools: list[Any] = list(tools or [])
    if effective_config.allow_image_cropping and admitted_images:
        existing_names = {
            t.name if isinstance(t, dspy.Tool) else getattr(t, "__name__", "")
            for t in all_tools
        }
        if "crop_image" not in existing_names:
            all_tools.append(
                build_rlm_image_crop_tool(
                    admitted_images, recorded_crops=recorded_crops
                )
            )

    tool_counter: dict[str, int] = {"total": 0}
    rlm, posture = build_bounded_rlm(
        signature,
        config=effective_config,
        tools=all_tools,
        sub_lm=sub_lm,
        interpreter_factory=interpreter_factory,
        history_processor=history_processor,
        _tool_counter=tool_counter,
    )

    call_kwargs: dict[str, Any] = dict(sanitized_inputs)
    if effective_history is not None:
        call_kwargs["history"] = effective_history

    if lm is not None:
        with dspy.context(lm=lm):
            pred = rlm(**call_kwargs)
    else:
        pred = rlm(**call_kwargs)

    output_fields = list(rlm.signature.output_fields)
    outputs = {name: getattr(pred, name, None) for name in output_fields}
    out_history = getattr(pred, "history", dspy.History(messages=[]))
    trajectory = list(getattr(pred, "trajectory", []) or [])
    final_reasoning = getattr(pred, "final_reasoning", None)
    if final_reasoning is not None:
        final_reasoning = str(final_reasoning)

    saved_history_meta: dict[str, Any] | None = None
    if save_history_path is not None:
        saved_history_meta = save_rlm_history(out_history, Path(save_history_path))

    history_dump = (
        out_history.model_dump(mode="json")
        if isinstance(out_history, dspy.History)
        else {"messages": []}
    )
    receipt: dict[str, Any] = {
        "schema_version": RLM_RECEIPT_SCHEMA_VERSION,
        "authority_status": "advisory_local_evidence_only",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dspy_version": str(getattr(dspy, "__version__", "unknown")),
        "sandbox_posture": posture,
        "zero_ambient_effects": posture == "pyodide_wasm_zero_ambient",
        "sandbox_policy": {
            "enable_read_paths": [],
            "enable_write_paths": [],
            "enable_env_vars": [],
            "enable_network_access": [],
            "sync_files": False,
            "sandbox_packages": (
                ["pillow"] if effective_config.allow_image_cropping else []
            ),
        },
        "config": effective_config.to_dict(),
        "input_keys": sorted(sanitized_inputs),
        "output_keys": output_fields,
        "iteration_count": len(trajectory),
        "trajectory_sha256": _canonical_sha256(trajectory),
        "history_message_count": len(history_dump.get("messages", [])),
        "history_sha256": _canonical_sha256(history_dump.get("messages", [])),
        "restores_interpreter_variables": False,
        "loaded_history": loaded_history_meta,
        "saved_history": saved_history_meta,
        "tool_call_counts": dict(tool_counter),
        "image_commitments": [c.to_dict() for c in image_commitments],
        "cropped_image_commitments": recorded_crops,
    }
    if receipt_path is not None:
        write_private_json_atomic(receipt_path, receipt, label="RLM run receipt")

    return RLMRunResult(
        prediction=pred,
        outputs=outputs,
        history=out_history,
        trajectory=trajectory,
        final_reasoning=final_reasoning,
        receipt=receipt,
    )
