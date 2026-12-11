# summary: "Explicit opt-in sandboxed DSPy 3.5 dspy.Flex builder, runner, and custody receipts."
# read_when:
#   - "Building or running opt-in sandboxed dspy.Flex modules or persisting Flex receipts."

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dspx.services.program_flex_state import (
    FLEX_SERIALIZATION_MODE,
    FLEX_STATE_FILENAME,
    FLEX_STATE_SCHEMA_VERSION,
    FlexOptInRequiredError,
    FlexSourceAudit,
    FlexSourceSafetyError,
    apply_flex_state,
    enumerate_flex_modules,
    extract_flex_state,
    load_flex_state,
    require_flex_opt_in,
    save_flex_state,
    validate_flex_state,
    verify_flex_module_source,
)
from dspx.services.program_rlm_support import (
    SandboxPosture,
    resolve_interpreter_factory,
    write_private_json_atomic,
)

FLEX_RECEIPT_SCHEMA_VERSION = "dspx-flex-run-receipt-v1"
_MAX_PREDICTOR_CALLS = 200

__all__ = [
    "FLEX_RECEIPT_SCHEMA_VERSION",
    "FLEX_SERIALIZATION_MODE",
    "FLEX_STATE_FILENAME",
    "FLEX_STATE_SCHEMA_VERSION",
    "FlexConfig",
    "FlexOptInRequiredError",
    "FlexRunResult",
    "FlexSourceAudit",
    "FlexSourceSafetyError",
    "apply_flex_state",
    "bind_verified_flex_source",
    "build_sandboxed_flex",
    "enumerate_flex_modules",
    "extract_flex_state",
    "load_flex_state",
    "run_sandboxed_flex",
    "save_flex_state",
    "validate_flex_state",
    "verify_flex_module_source",
]


@dataclass(frozen=True)
class FlexConfig:
    """Explicit opt-in policy for sandboxed DSPy 3.5 dspy.Flex execution."""

    allow_flex: bool = False
    max_predictor_calls: int = 32
    allow_image_cropping: bool = False
    allow_unsandboxed_local_interpreter: bool = False

    def __post_init__(self) -> None:
        if type(self.allow_flex) is not bool:
            raise ValueError("allow_flex must be a boolean")
        if (
            type(self.max_predictor_calls) is not int
            or not 1 <= self.max_predictor_calls <= _MAX_PREDICTOR_CALLS
        ):
            raise ValueError(
                f"max_predictor_calls must be an integer between 1 and {_MAX_PREDICTOR_CALLS}"
            )
        if type(self.allow_image_cropping) is not bool:
            raise ValueError("allow_image_cropping must be a boolean")
        if type(self.allow_unsandboxed_local_interpreter) is not bool:
            raise ValueError("allow_unsandboxed_local_interpreter must be a boolean")

    def to_dict(self) -> dict[str, object]:
        return {
            "allow_flex": self.allow_flex,
            "max_predictor_calls": self.max_predictor_calls,
            "allow_image_cropping": self.allow_image_cropping,
            "allow_unsandboxed_local_interpreter": (
                self.allow_unsandboxed_local_interpreter
            ),
        }


@dataclass(frozen=True)
class FlexRunResult:
    """Result and advisory custody receipt from one opt-in sandboxed dspy.Flex forward."""

    prediction: Any
    outputs: dict[str, Any]
    source_audit: dict[str, object]
    receipt: dict[str, Any]


def bind_verified_flex_source(
    flex: Any, module_src: str, *, allow_flex: bool = False
) -> FlexSourceAudit:
    """Statically audit module_src and bind it onto a dspy.Flex instance."""

    import dspy

    require_flex_opt_in(allow_flex, action="source binding")
    if not isinstance(flex, dspy.Flex):
        raise ValueError("flex must be a dspy.Flex instance")
    audit = verify_flex_module_source(module_src)
    flex.load_state({"module_src": module_src}, allow_unsafe_lm_state=False)
    return audit


def build_sandboxed_flex(
    signature: Any,
    *,
    config: FlexConfig | None = None,
    module_src: str | None = None,
    tools: Sequence[Any] | None = None,
    interpreter_factory: Callable[[], Any] | None = None,
) -> tuple[Any, FlexSourceAudit, SandboxPosture]:
    """Construct an opt-in sandboxed dspy.Flex module with AST-verified module_src."""

    import dspy

    effective_config = config or FlexConfig()
    require_flex_opt_in(effective_config.allow_flex, action="construction")
    checked_factory, posture = resolve_interpreter_factory(
        interpreter_factory=interpreter_factory,
        allow_image_cropping=effective_config.allow_image_cropping,
        allow_unsandboxed_local_interpreter=(
            effective_config.allow_unsandboxed_local_interpreter
        ),
    )

    if module_src is not None:
        verify_flex_module_source(module_src)

    flex = dspy.Flex(
        signature,
        tools=list(tools) if tools else None,
        interpreter_factory=checked_factory,
        max_predictor_calls=effective_config.max_predictor_calls,
    )
    if module_src is not None:
        audit = bind_verified_flex_source(flex, module_src, allow_flex=True)
    else:
        baseline_src = getattr(flex, "module_src", None)
        if not isinstance(baseline_src, str):
            raise FlexSourceSafetyError("Flex baseline module_src is missing")
        audit = verify_flex_module_source(baseline_src)
    return flex, audit, posture


def run_sandboxed_flex(
    flex: Any,
    *,
    inputs: Mapping[str, Any],
    config: FlexConfig | None = None,
    lm: Any | None = None,
    sandbox_posture: SandboxPosture = "pyodide_wasm_zero_ambient",
    receipt_path: Path | None = None,
) -> FlexRunResult:
    """Re-audit and execute an opt-in sandboxed dspy.Flex module with receipt custody."""

    import dspy

    effective_config = config or FlexConfig()
    require_flex_opt_in(effective_config.allow_flex, action="execution")
    if not isinstance(flex, dspy.Flex):
        raise ValueError("flex must be a dspy.Flex instance")
    src = getattr(flex, "module_src", None)
    if not isinstance(src, str):
        raise FlexSourceSafetyError("Flex module_src is missing")
    audit = verify_flex_module_source(src)

    if lm is not None:
        with dspy.context(lm=lm):
            pred = flex(**dict(inputs))
    else:
        pred = flex(**dict(inputs))

    output_fields = list(flex.signature.output_fields)
    outputs = {name: getattr(pred, name, None) for name in output_fields}
    receipt: dict[str, Any] = {
        "schema_version": FLEX_RECEIPT_SCHEMA_VERSION,
        "authority_status": "advisory_local_evidence_only",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dspy_version": str(getattr(dspy, "__version__", "unknown")),
        "allow_flex_opted_in": True,
        "contains_sandboxed_module_src": True,
        "sandbox_posture": sandbox_posture,
        "zero_ambient_effects": sandbox_posture == "pyodide_wasm_zero_ambient",
        "config": effective_config.to_dict(),
        "source_audit": audit.to_dict(),
        "input_keys": sorted(str(k) for k in inputs),
        "output_keys": output_fields,
    }
    if receipt_path is not None:
        write_private_json_atomic(receipt_path, receipt, label="Flex run receipt")

    return FlexRunResult(
        prediction=pred,
        outputs=outputs,
        source_audit=audit.to_dict(),
        receipt=receipt,
    )
