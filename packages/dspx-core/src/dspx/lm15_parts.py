# summary: "DSPx-owned rich lm15 domain parts, tool/reasoning specs, and preflight request validation."
# read_when:
#   - "Adding or modifying rich lm15 content parts, tool specs, reasoning config, or multimodal bounds."

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
from typing import TYPE_CHECKING, Any, Final, Literal, cast

if TYPE_CHECKING:
    from .provider_contract import ProviderRequest, ProviderTextPart

MAX_MESSAGES: Final = 256
MAX_INPUT_CHARS: Final = 1_000_000
MAX_OUTPUT_CHARS: Final = 1_000_000
MAX_TOOLS: Final = 64
MAX_TOOL_NAME_CHARS: Final = 128
MAX_TOOL_ARGS_BYTES: Final = 262_144
MAX_MEDIA_PART_BYTES: Final = 8_388_608
MAX_TOTAL_MEDIA_BYTES: Final = 16_777_216
MAX_USAGE_TOKENS: Final = 1_000_000_000

ALLOWED_IMAGE_MEDIA_TYPES: Final = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)
ALLOWED_AUDIO_MEDIA_TYPES: Final = frozenset(
    {"audio/wav", "audio/mpeg", "audio/mp3", "audio/ogg", "audio/flac", "audio/webm"}
)
ALLOWED_DOCUMENT_MEDIA_TYPES: Final = frozenset(
    {"application/pdf", "text/plain", "text/markdown", "application/json"}
)
ALLOWED_REASONING_EFFORTS: Final = frozenset(
    {"none", "minimal", "low", "medium", "high", "xhigh"}
)
ALLOWED_TOOL_CHOICE_MODES: Final = frozenset({"auto", "none", "required"})
ALLOWED_FINISH_REASONS: Final = frozenset(
    {"stop", "tool_call", "length", "content_filter", "error"}
)

MediaKind = Literal["image", "audio", "document"]
FinishReason = Literal["stop", "tool_call", "length", "content_filter", "error"]


@dataclass(frozen=True, slots=True)
class ProviderThinkingPart:
    """DSPx-owned native reasoning/thinking text part."""

    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProviderRefusalPart:
    """DSPx-owned refusal content part."""

    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProviderToolSpec:
    """DSPx-owned function tool declaration distinct from lm15.FunctionTool."""

    name: str = field(repr=False)
    description: str | None = field(default=None, repr=False)
    parameters: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class ProviderToolChoice:
    """DSPx-owned tool-selection directive distinct from lm15.ToolChoice."""

    mode: Literal["auto", "none", "required"] = "auto"
    allowed: tuple[str, ...] = ()
    parallel: bool | None = None


@dataclass(frozen=True, slots=True)
class ProviderReasoningConfig:
    """DSPx-owned reasoning configuration distinct from lm15.Reasoning."""

    effort: Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None = None
    thinking_budget: int | None = None
    summary: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderToolCallPart:
    """DSPx-owned structured function tool invocation emitted or replayed by an LM."""

    call_id: str = field(repr=False)
    name: str = field(repr=False)
    arguments: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class ProviderMediaPart:
    """DSPx-owned bounded inline-base64 multimodal part (image, audio, or document)."""

    kind: MediaKind
    media_type: str
    data_base64: str = field(repr=False)
    byte_count: int
    sha256: str
    detail: Literal["low", "high", "auto"] | None = None
    filename: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ProviderToolResultPart:
    """DSPx-owned tool execution result message part."""

    call_id: str = field(repr=False)
    content: tuple[ProviderTextPart | ProviderMediaPart, ...] = field(repr=False)
    name: str | None = field(default=None, repr=False)
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class ProviderRichMessage:
    """DSPx-owned multi-part message for rich lm15 tool, reasoning, and media turns."""

    role: Literal["system", "user", "assistant", "tool"] = field(repr=False)
    parts: tuple[Any, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProviderContentSummary:
    """Bounded secret-free summary of rich lm15 content for one invocation."""

    request_part_counts: dict[str, int] = field(default_factory=dict)
    response_part_counts: dict[str, int] = field(default_factory=dict)
    tool_count: int = 0
    tool_call_names: tuple[str, ...] = ()
    reasoning_requested: bool = False
    reasoning_present: bool = False
    reasoning_chars: int = 0
    multimodal_digests: tuple[dict[str, object], ...] = ()

    def with_response(
        self,
        *,
        response_part_counts: Mapping[str, int],
        tool_call_names: Sequence[str],
        reasoning_chars: int,
    ) -> ProviderContentSummary:
        return ProviderContentSummary(
            request_part_counts=dict(self.request_part_counts),
            response_part_counts=dict(response_part_counts),
            tool_count=self.tool_count,
            tool_call_names=tuple(tool_call_names[:64]),
            reasoning_requested=self.reasoning_requested,
            reasoning_present=reasoning_chars > 0,
            reasoning_chars=max(0, int(reasoning_chars)),
            multimodal_digests=self.multimodal_digests,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_part_counts": dict(self.request_part_counts),
            "response_part_counts": dict(self.response_part_counts),
            "tool_count": self.tool_count,
            "tool_call_names": list(self.tool_call_names),
            "reasoning_requested": self.reasoning_requested,
            "reasoning_present": self.reasoning_present,
            "reasoning_chars": self.reasoning_chars,
            "multimodal_digests": [dict(item) for item in self.multimodal_digests],
        }


def validate_inline_media(
    *,
    kind: MediaKind,
    media_type: object,
    data: object,
    url: object,
    path: object,
    file_id: object,
    detail: object = None,
) -> ProviderMediaPart | None:
    """Validate strictly inline base64 media; reject external URLs, paths, or file IDs."""
    allowed = {
        "image": ALLOWED_IMAGE_MEDIA_TYPES,
        "audio": ALLOWED_AUDIO_MEDIA_TYPES,
        "document": ALLOWED_DOCUMENT_MEDIA_TYPES,
    }[kind]
    if url is not None or path is not None or file_id is not None:
        return None
    if not isinstance(media_type, str) or media_type not in allowed:
        return None
    if not isinstance(data, str) or not data:
        return None
    if detail is not None and detail not in {"low", "high", "auto"}:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except Exception:
        return None
    if not raw or len(raw) > MAX_MEDIA_PART_BYTES:
        return None
    return ProviderMediaPart(
        kind=kind,
        media_type=media_type,
        data_base64=base64.b64encode(raw).decode("ascii"),
        byte_count=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        detail=cast(Literal["low", "high", "auto"] | None, detail),
    )


def valid_tool_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and 0 < len(name) <= MAX_TOOL_NAME_CHARS
        and name == name.strip()
        and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in name)
    )


def copy_json_object(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        raw = json.dumps(dict(value), ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    if len(raw.encode("utf-8")) > MAX_TOOL_ARGS_BYTES:
        return None
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else None


def validate_rich_provider_request(
    request: ProviderRequest,
    *,
    expected_model: str,
) -> ProviderContentSummary:
    """Validate a direct ProviderRequest (plain or rich lm15) and return a secret-free summary."""
    from .provider_contract import ProviderMessage, ProviderRequest, ProviderTextPart

    if type(request) is not ProviderRequest or request.model != expected_model:
        raise ValueError("provider request identity is invalid")
    if request.image_binding is not None:
        raise ValueError("provider image admission is unavailable")
    if (
        type(request.messages) is not tuple
        or not 0 < len(request.messages) <= MAX_MESSAGES
    ):
        raise ValueError("provider request message count is invalid")
    if type(request.tools) is not tuple or len(request.tools) > MAX_TOOLS:
        raise ValueError("provider request tools are invalid")

    for spec in request.tools:
        if (
            type(spec) is not ProviderToolSpec
            or not valid_tool_name(spec.name)
            or copy_json_object(spec.parameters) is None
        ):
            raise ValueError("provider tool spec is invalid")
    if request.tool_choice is not None:
        tc = request.tool_choice
        if (
            type(tc) is not ProviderToolChoice
            or tc.mode not in ALLOWED_TOOL_CHOICE_MODES
            or (tc.mode == "none" and (tc.allowed or tc.parallel is not None))
            or any(not valid_tool_name(name) for name in tc.allowed)
        ):
            raise ValueError("provider tool_choice is invalid")
    if request.reasoning is not None:
        rc = request.reasoning
        if type(rc) is not ProviderReasoningConfig or (
            rc.effort is not None and rc.effort not in ALLOWED_REASONING_EFFORTS
        ):
            raise ValueError("provider reasoning config is invalid")

    total_chars = 0
    total_media_bytes = 0
    part_counts: dict[str, int] = {}
    media_digests: list[dict[str, object]] = []

    def bump(kind: str) -> None:
        part_counts[kind] = part_counts.get(kind, 0) + 1

    def record_media(media: ProviderMediaPart) -> None:
        nonlocal total_media_bytes
        if media.byte_count > MAX_MEDIA_PART_BYTES:
            raise ValueError("provider media part exceeds byte bound")
        total_media_bytes += media.byte_count
        media_digests.append(
            {
                "kind": media.kind,
                "media_type": media.media_type,
                "byte_count": media.byte_count,
                "sha256": media.sha256,
            }
        )

    for msg in request.messages:
        if type(msg) is ProviderMessage:
            if (
                msg.role not in {"system", "user", "assistant"}
                or type(msg.text) is not str
            ):
                raise ValueError("provider request message is invalid")
            total_chars += len(msg.text)
            bump("text")
            continue
        if type(msg) is not ProviderRichMessage:
            raise ValueError("provider request message is invalid")
        if (
            msg.role not in {"system", "user", "assistant", "tool"}
            or type(msg.parts) is not tuple
            or not msg.parts
        ):
            raise ValueError("provider rich message is invalid")
        for part in msg.parts:
            if type(part) is ProviderTextPart:
                if type(part.text) is not str:
                    raise ValueError("provider text part is invalid")
                total_chars += len(part.text)
                bump("text")
            elif type(part) is ProviderThinkingPart:
                if msg.role != "assistant" or type(part.text) is not str:
                    raise ValueError("provider thinking part is invalid")
                total_chars += len(part.text)
                bump("thinking")
            elif type(part) is ProviderToolCallPart:
                if (
                    msg.role != "assistant"
                    or not isinstance(part.call_id, str)
                    or not part.call_id
                    or not valid_tool_name(part.name)
                    or copy_json_object(part.arguments) is None
                ):
                    raise ValueError("provider tool call part is invalid")
                bump("tool_call")
            elif type(part) is ProviderToolResultPart:
                if (
                    msg.role != "tool"
                    or not isinstance(part.call_id, str)
                    or not part.call_id
                    or type(part.content) is not tuple
                    or not part.content
                ):
                    raise ValueError("provider tool result part is invalid")
                for sub in part.content:
                    if type(sub) is ProviderTextPart:
                        total_chars += len(sub.text)
                    elif type(sub) is ProviderMediaPart and sub.kind == "image":
                        record_media(sub)
                    else:
                        raise ValueError("provider tool result content is invalid")
                bump("tool_result")
            elif type(part) is ProviderMediaPart:
                if msg.role != "user":
                    raise ValueError("provider media part requires user role")
                record_media(part)
                bump(part.kind)
            else:
                raise ValueError("provider rich part type is invalid")

    if total_chars > MAX_INPUT_CHARS or total_media_bytes > MAX_TOTAL_MEDIA_BYTES:
        raise ValueError("provider request exceeds the input bound")

    return ProviderContentSummary(
        request_part_counts=part_counts,
        tool_count=len(request.tools),
        reasoning_requested=(
            request.reasoning is not None and request.reasoning.effort != "none"
        ),
        multimodal_digests=tuple(media_digests[:32]),
    )


def aggregate_content_summaries(
    summaries: Sequence[ProviderContentSummary],
) -> dict[str, Any]:
    """Aggregate secret-free ProviderContentSummary records for run receipts."""
    req_counts: dict[str, int] = {}
    resp_counts: dict[str, int] = {}
    tool_names: list[str] = []
    seen_tools: set[str] = set()
    digests: list[dict[str, object]] = []
    seen_digests: set[tuple[object, ...]] = set()
    max_tools = 0
    reasoning_invocations = 0
    reasoning_chars_total = 0

    for item in summaries:
        max_tools = max(max_tools, item.tool_count)
        for k, v in item.request_part_counts.items():
            req_counts[k] = req_counts.get(k, 0) + int(v)
        for k, v in item.response_part_counts.items():
            resp_counts[k] = resp_counts.get(k, 0) + int(v)
        if item.reasoning_present:
            reasoning_invocations += 1
            reasoning_chars_total += item.reasoning_chars
        for name in item.tool_call_names:
            if name not in seen_tools and len(tool_names) < 64:
                seen_tools.add(name)
                tool_names.append(name)
        for digest in item.multimodal_digests:
            key = (digest.get("kind"), digest.get("media_type"), digest.get("sha256"))
            if key not in seen_digests and len(digests) < 32:
                seen_digests.add(key)
                digests.append(dict(digest))

    return {
        "invocation_count": len(summaries),
        "request_part_counts": req_counts,
        "response_part_counts": resp_counts,
        "tool_declarations_max": max_tools,
        "tool_call_names": tool_names,
        "reasoning_invocations": reasoning_invocations,
        "reasoning_chars_total": reasoning_chars_total,
        "multimodal_digests": digests,
    }
