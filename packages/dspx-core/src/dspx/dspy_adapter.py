# summary: "DSPy 3.5 XMLAdapter-first runtime adapter, native dspy.Reasoning helpers, and lm15 receipt projections."
# read_when:
#   - "Changing DSPx default adapter selection, native dspy.Reasoning handling, or lm15 receipt metadata."

from __future__ import annotations

from collections.abc import Mapping
from importlib.metadata import PackageNotFoundError, version
import os
from typing import Any, Final, cast

from .lm15_parts import aggregate_content_summaries

LM15_RECEIPT_SCHEMA: Final = "dspx-lm15-receipt-v1"

_ADAPTER_TYPES: tuple[type[Any], type[Any]] | None = None


def _reasoning_alias_signature(signature: Any) -> tuple[Any, dict[str, str]]:
    """Map DSPy 3.5's fallback wire field (e.g. plan) back to its declared reasoning name."""
    aliases = {
        name: str(orig)
        for name, field in signature.output_fields.items()
        if (orig := (field.json_schema_extra or {}).get("__dspy_reasoning_field"))
        and orig != name
        and orig not in signature.fields
    }
    if not aliases:
        return signature, {}
    import dspy

    remapped = {aliases.get(k, k): v for k, v in signature.fields.items()}
    return cast(Any, dspy.Signature)(remapped, signature.instructions), aliases


def _parse_with_reasoning_alias(
    base_cls: type[Any], adapter: Any, signature: Any, completion: str
) -> dict[str, Any]:
    """Parse with DSPy 3.5's canonical wire signature first, accepting explicit reasoning tag aliases."""
    from dspy.utils.exceptions import AdapterParseError

    raw_parse = getattr(base_cls.parse, "__wrapped__", base_cls.parse)
    try:
        return cast(dict[str, Any], raw_parse(adapter, signature, completion))
    except AdapterParseError as first_error:
        alias_sig, aliases = _reasoning_alias_signature(signature)
        if not aliases:
            raise
        try:
            parsed = cast(dict[str, Any], raw_parse(adapter, alias_sig, completion))
        except AdapterParseError:
            raise first_error from None
        reverse = {orig: name for name, orig in aliases.items()}
        return {reverse.get(k, k): v for k, v in parsed.items()}


def _adapter_classes() -> tuple[type[Any], type[Any]]:
    global _ADAPTER_TYPES
    if _ADAPTER_TYPES is None:
        import dspy

        class DSPxJSONAdapter(dspy.JSONAdapter):
            """JSON fallback adapter preserving DSPy 3.5 native Reasoning and field aliases."""

            def parse(self, signature: Any, completion: str) -> dict[str, Any]:
                return _parse_with_reasoning_alias(
                    dspy.JSONAdapter, self, signature, completion
                )

        class DSPxXMLAdapter(dspy.XMLAdapter):
            """DSPx's canonical DSPy 3.5 XMLAdapter with native function calling and Reasoning."""

            def __init__(
                self,
                *,
                use_native_function_calling: bool = True,
                use_json_adapter_fallback: bool = True,
                parallel_tool_calls: bool | None = None,
                callbacks: list[Any] | None = None,
                native_response_types: list[type[Any]] | None = None,
            ) -> None:
                super().__init__(
                    callbacks=callbacks,
                    use_native_function_calling=use_native_function_calling,
                    native_response_types=native_response_types,
                    use_json_adapter_fallback=use_json_adapter_fallback,
                    parallel_tool_calls=parallel_tool_calls,
                )

            def _make_json_adapter_fallback(self) -> Any:
                return DSPxJSONAdapter(
                    use_native_function_calling=self.use_native_function_calling,
                    parallel_tool_calls=self.parallel_tool_calls,
                )

            def parse(self, signature: Any, completion: str) -> dict[str, Any]:
                return _parse_with_reasoning_alias(
                    dspy.XMLAdapter, self, signature, completion
                )

        _ADAPTER_TYPES = (DSPxXMLAdapter, DSPxJSONAdapter)
    return _ADAPTER_TYPES


def default_dspy_adapter(
    *,
    use_native_function_calling: bool = True,
    use_json_adapter_fallback: bool = True,
    parallel_tool_calls: bool | None = None,
) -> Any:
    """Return DSPx's canonical DSPy 3.5 XMLAdapter-first runtime adapter."""
    xml_cls, _ = _adapter_classes()
    return xml_cls(
        use_native_function_calling=use_native_function_calling,
        use_json_adapter_fallback=use_json_adapter_fallback,
        parallel_tool_calls=parallel_tool_calls,
    )


def resolve_dspy_adapter(
    name: str | None = None,
    *,
    use_native_function_calling: bool = True,
    use_json_adapter_fallback: bool = True,
) -> Any:
    """Resolve an explicit adapter selector (`xml`, `chat`, `json`) defaulting to `xml`."""
    import dspy

    raw = (
        (name if name is not None else os.getenv("DSPX_ADAPTER") or "xml")
        .strip()
        .lower()
    )
    if raw in {"", "xml", "xml_adapter"}:
        return default_dspy_adapter(
            use_native_function_calling=use_native_function_calling,
            use_json_adapter_fallback=use_json_adapter_fallback,
        )
    if raw in {"chat", "chat_adapter"}:
        return dspy.ChatAdapter(
            use_native_function_calling=use_native_function_calling,
            use_json_adapter_fallback=use_json_adapter_fallback,
        )
    if raw in {"json", "json_adapter"}:
        _, json_cls = _adapter_classes()
        return json_cls(use_native_function_calling=use_native_function_calling)
    raise ValueError(
        f"unsupported DSPx adapter {raw!r}; expected one of: xml, chat, json"
    )


def serialize_reasoning_field(value: object) -> object:
    """Serialize native dspy.Reasoning to plain text while leaving other types intact."""
    import dspy

    if isinstance(value, dspy.Reasoning):
        return value.content
    return value


def extract_reasoning_summary(
    prediction: object,
    *,
    lm: object | None = None,
) -> dict[str, Any]:
    """Return bounded secret-free metadata describing native or adapter-parsed dspy.Reasoning."""
    import dspy

    raw: Any = None
    if isinstance(prediction, Mapping):
        raw = cast(Mapping[str, Any], prediction).get("reasoning")
    else:
        raw = getattr(prediction, "reasoning", None)
    is_native_type = isinstance(raw, dspy.Reasoning)
    text = (
        cast(Any, raw).content
        if is_native_type
        else (raw if isinstance(raw, str) else None)
    )
    supports_native = (
        bool(getattr(lm, "supports_reasoning", False)) if lm is not None else False
    )
    source = (
        "native_thinking"
        if text and supports_native
        else ("adapter_field" if text else "absent")
    )
    return {
        "present": bool(text),
        "is_dspy_reasoning": is_native_type,
        "char_count": len(text) if text else 0,
        "source": source,
    }


def _dspy_version_label() -> str | None:
    try:
        return version("dspy")
    except PackageNotFoundError:
        return None


def build_lm15_receipt_context(
    *,
    lm: object | None = None,
    adapter: object | None = None,
) -> dict[str, Any]:
    """Build bounded secret-free DSPy 3.5 adapter and lm15 content metadata for run receipts."""
    import dspy

    resolved_adapter = (
        adapter if adapter is not None else getattr(dspy.settings, "adapter", None)
    )
    adapter_class = (
        type(resolved_adapter).__name__
        if resolved_adapter is not None
        else "XMLAdapter"
    )
    native_fc = bool(
        getattr(resolved_adapter, "use_native_function_calling", True)
        if resolved_adapter is not None
        else True
    )
    supports_fc = (
        bool(getattr(lm, "supports_function_calling", False))
        if lm is not None
        else False
    )
    supports_reasoning = (
        bool(getattr(lm, "supports_reasoning", False)) if lm is not None else False
    )
    supports_multimodal = (
        bool(getattr(lm, "enable_multimodal", False)) if lm is not None else False
    )
    supported_params = (
        sorted(str(p) for p in getattr(lm, "supported_params", ()))
        if lm is not None
        else []
    )

    provider = getattr(lm, "provider", None) if lm is not None else None
    summaries = (
        getattr(provider, "content_summaries", ()) if provider is not None else ()
    )
    content_summary = aggregate_content_summaries(summaries)

    return {
        "schema_version": LM15_RECEIPT_SCHEMA,
        "dspy_version": _dspy_version_label(),
        "adapter_class": adapter_class,
        "native_function_calling": native_fc,
        "engine_capabilities": {
            "supports_function_calling": supports_fc,
            "supports_reasoning": supports_reasoning,
            "supports_multimodal": supports_multimodal,
            "supported_params": supported_params,
        },
        "content_summary": content_summary,
    }
