# summary: "Bounded pure and confined local-read tool wrappers, policy gates, and secret-free audit records for DSPy 3.5 ReAct."
# read_when:
#   - "Changing ReAct tool effect classes, tool call budgets, confined local-read tools, or registry tool admission."

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from typing import Any, Final, Literal

from dspx.lm15_parts import valid_tool_name
from dspx.redaction import sanitize_diagnostic_text
from dspx.security import confine_path

ToolEffectClass = Literal["pure", "local_read"]

ALLOWED_EFFECT_CLASSES: Final = frozenset({"pure", "local_read"})
ALLOWED_PURE_CAPABILITIES: Final = frozenset({"pure"})
LOCAL_READ_CAPABILITIES: Final = frozenset(
    {"local_read", "filesystem.read", "filesystem_read"}
)
ALLOWED_ALL_CAPABILITIES: Final = ALLOWED_PURE_CAPABILITIES | LOCAL_READ_CAPABILITIES
MAX_BOUNDED_TOOLS: Final = 32
MAX_TOOL_OUTPUT_CHARS_CEILING: Final = 65_536
_DEFAULT_LOCAL_READ_BYTES: Final = 32_768

__all__ = [
    "ALLOWED_ALL_CAPABILITIES",
    "ALLOWED_EFFECT_CLASSES",
    "ALLOWED_PURE_CAPABILITIES",
    "BoundedToolSpec",
    "LOCAL_READ_CAPABILITIES",
    "ToolBudgetError",
    "ToolCallRecord",
    "ToolEffectClass",
    "ToolPolicyError",
    "make_confined_local_read_tool",
    "make_inline_lookup_tool",
    "resolve_bounded_registry_tools",
    "wrap_bounded_react_tools",
]


class ToolPolicyError(ValueError):
    """Raised when a tool violates DSPx ReAct effect-class or naming policy."""


class ToolBudgetError(RuntimeError):
    """Raised when a ReAct execution exceeds its configured tool call budget."""


@dataclass(frozen=True, slots=True)
class BoundedToolSpec:
    """Explicitly classified pure or confined local-read tool for graduated dspy.ReAct."""

    func: Any
    effect_class: ToolEffectClass = "pure"
    name: str | None = None
    desc: str | None = None
    max_calls: int | None = None
    allowed_read_root: Path | None = None

    def __post_init__(self) -> None:
        if self.effect_class not in ALLOWED_EFFECT_CLASSES:
            raise ToolPolicyError(
                f"unsupported tool effect_class {self.effect_class!r}; "
                f"expected one of {sorted(ALLOWED_EFFECT_CLASSES)}"
            )
        if self.max_calls is not None and (
            isinstance(self.max_calls, bool)
            or not isinstance(self.max_calls, int)
            or self.max_calls < 1
        ):
            raise ToolPolicyError("BoundedToolSpec.max_calls must be a positive int")


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """Secret-free audit record for one bounded ReAct tool invocation."""

    call_index: int
    name: str
    effect_class: ToolEffectClass
    args_sha256: str
    result_sha256: str
    result_chars: int
    truncated: bool
    is_error: bool
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_index": self.call_index,
            "name": self.name,
            "effect_class": self.effect_class,
            "args_sha256": self.args_sha256,
            "result_sha256": self.result_sha256,
            "result_chars": self.result_chars,
            "truncated": self.truncated,
            "is_error": self.is_error,
            "duration_ms": round(self.duration_ms, 3),
        }


def _sha256_json(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _check_declared_capabilities(
    fn: object,
    *,
    effect_class: ToolEffectClass,
    allow_local_read: bool,
    tool_name: str,
) -> None:
    raw_caps = getattr(fn, "_dspx_capabilities", None)
    if not raw_caps:
        return
    caps = {str(cap).strip().lower() for cap in raw_caps if str(cap).strip()}
    blocked = sorted(caps - ALLOWED_ALL_CAPABILITIES)
    if blocked:
        raise ToolPolicyError(
            f"tool {tool_name!r} declares disallowed capabilities: {blocked}"
        )
    if (caps & LOCAL_READ_CAPABILITIES) and (
        effect_class != "local_read" or not allow_local_read
    ):
        raise ToolPolicyError(
            f"tool {tool_name!r} requires effect_class='local_read' and allow_local_read=True"
        )


def _bound_tool_result(value: Any, *, max_output_chars: int) -> tuple[Any, int, bool]:
    if isinstance(value, str):
        if len(value) <= max_output_chars:
            return value, len(value), False
        clipped = value[:max_output_chars] + "...[truncated]"
        return clipped, len(value), True
    try:
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        serialized = str(value)
    if len(serialized) <= max_output_chars:
        return value, len(serialized), False
    return serialized[:max_output_chars] + "...[truncated]", len(serialized), True


def wrap_bounded_react_tools(
    tools: Sequence[Any] | None,
    *,
    max_tool_calls: int,
    per_tool_max_calls: int | None,
    max_tool_output_chars: int,
    allow_local_read: bool,
    audit_records: list[ToolCallRecord],
    counter: dict[str, int],
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Validate and wrap pure/local tools for graduated DSPy 3.5 dspy.ReAct."""

    import dspy

    if not tools:
        return [], []
    if len(tools) > MAX_BOUNDED_TOOLS:
        raise ToolPolicyError(
            f"ReAct tool count {len(tools)} exceeds ceiling {MAX_BOUNDED_TOOLS}"
        )
    if (
        isinstance(max_tool_output_chars, bool)
        or not isinstance(max_tool_output_chars, int)
        or not 64 <= max_tool_output_chars <= MAX_TOOL_OUTPUT_CHARS_CEILING
    ):
        raise ToolPolicyError(
            f"max_tool_output_chars must be an int between 64 and {MAX_TOOL_OUTPUT_CHARS_CEILING}"
        )

    wrapped: list[Any] = []
    descriptors: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for raw in tools:
        if isinstance(raw, BoundedToolSpec):
            spec = raw
        else:
            spec = BoundedToolSpec(func=raw, effect_class="pure")

        if spec.effect_class == "local_read" and not allow_local_read:
            raise ToolPolicyError(
                "local_read tools require explicit ReActConfig(allow_local_read=True)"
            )

        base_tool = (
            spec.func
            if isinstance(spec.func, dspy.Tool)
            else dspy.Tool(spec.func, name=spec.name, desc=spec.desc)
        )
        tool_name = str(spec.name or base_tool.name)
        if tool_name == "submit":
            raise ToolPolicyError(
                "'submit' is reserved by DSPy 3.5 dspy.ReAct for its typed final-output tool"
            )
        if not valid_tool_name(tool_name):
            raise ToolPolicyError(f"invalid ReAct tool name {tool_name!r}")
        if tool_name in seen_names:
            raise ToolPolicyError(f"duplicate ReAct tool name {tool_name!r}")
        seen_names.add(tool_name)

        original_fn = base_tool.func
        _check_declared_capabilities(
            original_fn,
            effect_class=spec.effect_class,
            allow_local_read=allow_local_read,
            tool_name=tool_name,
        )

        effective_per_tool_cap = (
            spec.max_calls if spec.max_calls is not None else per_tool_max_calls
        )

        def _make_guarded(
            fn: Callable[..., Any],
            name: str,
            effect_class: ToolEffectClass,
            per_tool_cap: int | None,
        ) -> Callable[..., Any]:
            def _guarded(*args: Any, **kwargs: Any) -> Any:
                total = counter.get("total", 0)
                per_count = counter.get(name, 0)
                args_digest = _sha256_json({"args": args, "kwargs": kwargs})
                started = time.perf_counter()
                if total >= max_tool_calls:
                    elapsed = (time.perf_counter() - started) * 1000.0
                    audit_records.append(
                        ToolCallRecord(
                            call_index=len(audit_records) + 1,
                            name=name,
                            effect_class=effect_class,
                            args_sha256=args_digest,
                            result_sha256=_sha256_json("budget_exceeded"),
                            result_chars=0,
                            truncated=False,
                            is_error=True,
                            duration_ms=elapsed,
                        )
                    )
                    raise ToolBudgetError(
                        f"ReAct tool call budget exceeded ({max_tool_calls}) on tool '{name}'"
                    )
                if per_tool_cap is not None and per_count >= per_tool_cap:
                    elapsed = (time.perf_counter() - started) * 1000.0
                    audit_records.append(
                        ToolCallRecord(
                            call_index=len(audit_records) + 1,
                            name=name,
                            effect_class=effect_class,
                            args_sha256=args_digest,
                            result_sha256=_sha256_json("per_tool_budget_exceeded"),
                            result_chars=0,
                            truncated=False,
                            is_error=True,
                            duration_ms=elapsed,
                        )
                    )
                    raise ToolBudgetError(
                        f"ReAct per-tool call budget exceeded ({per_tool_cap}) on tool '{name}'"
                    )

                counter["total"] = total + 1
                counter[name] = per_count + 1
                try:
                    result = fn(*args, **kwargs)
                except Exception as exc:
                    elapsed = (time.perf_counter() - started) * 1000.0
                    safe_msg = sanitize_diagnostic_text(str(exc), limit=240)
                    audit_records.append(
                        ToolCallRecord(
                            call_index=len(audit_records) + 1,
                            name=name,
                            effect_class=effect_class,
                            args_sha256=args_digest,
                            result_sha256=_sha256_json(safe_msg),
                            result_chars=len(safe_msg),
                            truncated=False,
                            is_error=True,
                            duration_ms=elapsed,
                        )
                    )
                    raise RuntimeError(
                        f"bounded tool '{name}' failed: {safe_msg}"
                    ) from None

                bounded_value, raw_chars, was_truncated = _bound_tool_result(
                    result, max_output_chars=max_tool_output_chars
                )
                elapsed = (time.perf_counter() - started) * 1000.0
                audit_records.append(
                    ToolCallRecord(
                        call_index=len(audit_records) + 1,
                        name=name,
                        effect_class=effect_class,
                        args_sha256=args_digest,
                        result_sha256=_sha256_json(bounded_value),
                        result_chars=raw_chars,
                        truncated=was_truncated,
                        is_error=False,
                        duration_ms=elapsed,
                    )
                )
                return bounded_value

            return _guarded

        wrapped_tool = dspy.Tool(
            _make_guarded(
                original_fn, tool_name, spec.effect_class, effective_per_tool_cap
            ),
            name=tool_name,
            desc=spec.desc or base_tool.desc,
            args=base_tool.args,
            arg_types=base_tool.arg_types,
        )
        wrapped.append(wrapped_tool)
        descriptors.append(
            {
                "name": tool_name,
                "effect_class": spec.effect_class,
                "max_calls": effective_per_tool_cap,
                "args_schema": dict(base_tool.args or {}),
            }
        )

    return wrapped, descriptors


def make_inline_lookup_tool(
    name: str,
    records: Mapping[str, str],
    *,
    description: str = "Look up an exact key from a bounded in-memory table.",
) -> BoundedToolSpec:
    """Create a deterministic zero-effect pure lookup tool for bounded ReAct runs."""

    if not valid_tool_name(name) or name == "submit":
        raise ToolPolicyError(f"invalid inline lookup tool name {name!r}")
    frozen = {str(k): str(v) for k, v in records.items()}

    def lookup(key: str) -> str:
        """Return the value for an exact key from the bounded in-memory table."""
        return frozen.get(str(key), "")

    return BoundedToolSpec(
        func=lookup,
        effect_class="pure",
        name=name,
        desc=description,
    )


def make_confined_local_read_tool(
    root_dir: Path,
    *,
    name: str = "read_local_file",
    max_bytes: int = _DEFAULT_LOCAL_READ_BYTES,
    description: str = "Read a bounded UTF-8 text file confined inside an explicit local root.",
) -> BoundedToolSpec:
    """Create a symlink-checked, root-confined read-only local file tool."""

    if not valid_tool_name(name) or name == "submit":
        raise ToolPolicyError(f"invalid local_read tool name {name!r}")
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or not 1 <= max_bytes <= 262_144
    ):
        raise ToolPolicyError("max_bytes must be an int between 1 and 262144")
    root = Path(root_dir).expanduser().resolve()
    if not root.is_dir():
        raise ToolPolicyError(f"local_read root does not exist: {root}")

    def read_local_file(relative_path: str) -> str:
        """Read a UTF-8 text file located inside the confined local root directory."""
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise ValueError("relative_path must be a non-empty string")
        raw = Path(relative_path)
        if raw.is_absolute():
            raise ValueError("absolute paths are forbidden in confined local_read")
        candidate = root / raw
        for ancestor in (candidate, *candidate.parents):
            if ancestor == root:
                break
            if ancestor.is_symlink():
                raise ValueError("symlinks are forbidden in confined local_read")
        confined = confine_path(root, relative_path, strict=True)
        if not confined.is_file():
            raise FileNotFoundError("requested local file does not exist")
        data = confined.read_bytes()
        if len(data) > max_bytes:
            return data[:max_bytes].decode("utf-8", errors="replace") + "...[truncated]"
        return data.decode("utf-8", errors="replace")

    setattr(read_local_file, "_dspx_capabilities", ["local_read"])
    return BoundedToolSpec(
        func=read_local_file,
        effect_class="local_read",
        name=name,
        desc=description,
        allowed_read_root=root,
    )


def resolve_bounded_registry_tools(
    names: Sequence[str],
    *,
    allow_local_read: bool = False,
) -> list[BoundedToolSpec]:
    """Resolve explicitly named registry tools, admitting only pure/local-read tools."""

    from dspx.tools.registry import ensure_default_tools, get_descriptor, get_tool

    ensure_default_tools()
    specs: list[BoundedToolSpec] = []
    for raw_name in names:
        tool_name = str(raw_name).strip()
        if not tool_name:
            raise ToolPolicyError("registry tool name must not be blank")
        try:
            fn = get_tool(tool_name)
        except KeyError as exc:
            raise ToolPolicyError(f"unknown registry tool {tool_name!r}") from exc
        try:
            descriptor = get_descriptor(tool_name)
        except KeyError:
            descriptor = None
        if descriptor is not None and descriptor.kind == "openapi":
            raise ToolPolicyError(
                f"OpenAPI network tool {tool_name!r} is disallowed in bounded ReAct"
            )
        caps = {
            str(c).strip().lower()
            for c in (descriptor.capabilities if descriptor else [])
            if str(c).strip()
        }
        blocked = sorted(caps - ALLOWED_ALL_CAPABILITIES)
        if blocked:
            raise ToolPolicyError(
                f"registry tool {tool_name!r} declares disallowed capabilities: {blocked}"
            )
        is_local_read = bool(caps & LOCAL_READ_CAPABILITIES)
        if is_local_read and not allow_local_read:
            raise ToolPolicyError(
                f"registry tool {tool_name!r} requires allow_local_read=True"
            )
        effect_class: ToolEffectClass = "local_read" if is_local_read else "pure"
        specs.append(
            BoundedToolSpec(
                func=fn,
                effect_class=effect_class,
                name=tool_name,
                desc=descriptor.description if descriptor else None,
            )
        )
    return specs
