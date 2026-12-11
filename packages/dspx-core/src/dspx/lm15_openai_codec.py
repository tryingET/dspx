# summary: "OpenAI Chat Completions wire codec for rich DSPx lm15 tool, reasoning, and multimodal requests."
# read_when:
#   - "Changing OpenAI-compatible HTTP payload encoding or response parsing for tools, reasoning, or media."

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import TYPE_CHECKING, Any, Final, cast

from .lm15_parts import (
    MAX_OUTPUT_CHARS,
    MAX_TOOLS,
    MAX_TOOL_ARGS_BYTES,
    MAX_USAGE_TOKENS,
    FinishReason,
    ProviderContentSummary,
    ProviderMediaPart,
    ProviderRichMessage,
    ProviderThinkingPart,
    ProviderToolCallPart,
    ProviderToolResultPart,
    copy_json_object,
    valid_tool_name,
    validate_rich_provider_request,
)

if TYPE_CHECKING:
    from .provider_contract import ProviderRequest

_AUDIO_FORMAT_MAP: Final = {
    "audio/wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/webm": "webm",
}
_OPENAI_FINISH_REASON_MAP: Final[dict[str | None, str]] = {
    None: "stop",
    "stop": "stop",
    "tool_calls": "tool_call",
    "function_call": "tool_call",
    "length": "length",
    "content_filter": "content_filter",
}
_USAGE_KEYS: Final = frozenset({"prompt_tokens", "completion_tokens", "total_tokens"})
_MESSAGE_NULL_ONLY_KEYS: Final = frozenset({"annotations", "audio", "function_call"})
_MESSAGE_REASONING_KEYS: Final = frozenset({"reasoning", "reasoning_content"})
_USAGE_DETAIL_KEYS: Final = frozenset(
    {"prompt_tokens_details", "completion_tokens_details"}
)


@dataclass(frozen=True, slots=True)
class ParsedOpenAIResponse:
    """Validated structured response extracted from OpenAI Chat Completions JSON."""

    text: str = field(repr=False)
    usage: dict[str, int]
    observed_model: str
    reasoning: str | None = field(default=None, repr=False)
    tool_calls: tuple[ProviderToolCallPart, ...] = field(default=(), repr=False)
    finish_reason: FinishReason = "stop"
    refusal: str | None = field(default=None, repr=False)


class OpenAIResponseValidationError(Exception):
    """Raised when an OpenAI-compatible wire response violates strict schema bounds."""

    def __init__(self, observed_model: str | None = None) -> None:
        super().__init__("invalid response")
        self.observed_model = observed_model


def _encode_media_block(part: ProviderMediaPart) -> dict[str, object]:
    if part.kind == "image":
        image_obj: dict[str, object] = {
            "url": f"data:{part.media_type};base64,{part.data_base64}"
        }
        if part.detail is not None:
            image_obj["detail"] = part.detail
        return {"type": "image_url", "image_url": image_obj}
    if part.kind == "audio":
        return {
            "type": "input_audio",
            "input_audio": {
                "data": part.data_base64,
                "format": _AUDIO_FORMAT_MAP.get(part.media_type, "wav"),
            },
        }
    file_obj: dict[str, object] = {
        "file_data": f"data:{part.media_type};base64,{part.data_base64}"
    }
    if part.filename:
        file_obj["filename"] = part.filename
    return {"type": "file", "file": file_obj}


def openai_chat_request_payload(
    request: ProviderRequest,
    *,
    model: str,
) -> tuple[dict[str, object], ProviderContentSummary]:
    """Serialize a validated ProviderRequest into OpenAI Chat Completions wire JSON."""
    from .provider_contract import ProviderMessage, ProviderTextPart

    summary = validate_rich_provider_request(request, expected_model=model)
    wire_messages: list[dict[str, object]] = []
    for msg in request.messages:
        if type(msg) is ProviderMessage:
            wire_messages.append({"role": msg.role, "content": msg.text})
            continue
        rich = cast(ProviderRichMessage, msg)
        if rich.role == "tool":
            for part in rich.parts:
                tr = cast(ProviderToolResultPart, part)
                if len(tr.content) == 1 and type(tr.content[0]) is ProviderTextPart:
                    content: object = tr.content[0].text
                else:
                    content = [
                        {"type": "text", "text": sub.text}
                        if type(sub) is ProviderTextPart
                        else _encode_media_block(cast(ProviderMediaPart, sub))
                        for sub in tr.content
                    ]
                row: dict[str, object] = {
                    "role": "tool",
                    "tool_call_id": tr.call_id,
                    "content": content,
                }
                if tr.name:
                    row["name"] = tr.name
                wire_messages.append(row)
            continue
        if rich.role == "assistant":
            texts = [p.text for p in rich.parts if type(p) is ProviderTextPart]
            thoughts = [p.text for p in rich.parts if type(p) is ProviderThinkingPart]
            calls = [p for p in rich.parts if type(p) is ProviderToolCallPart]
            row = {
                "role": "assistant",
                "content": "".join(texts) if texts or not calls else None,
            }
            if thoughts:
                row["reasoning_content"] = "".join(thoughts)
            if calls:
                row["tool_calls"] = [
                    {
                        "id": call.call_id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(
                                dict(call.arguments),
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                        },
                    }
                    for call in calls
                ]
            wire_messages.append(row)
            continue
        blocks = [
            {"type": "text", "text": p.text}
            if type(p) is ProviderTextPart
            else _encode_media_block(cast(ProviderMediaPart, p))
            for p in rich.parts
        ]
        wire_messages.append({"role": rich.role, "content": blocks})

    payload: dict[str, object] = {"model": model, "messages": wire_messages}
    if request.tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    **(
                        {"description": spec.description}
                        if spec.description is not None
                        else {}
                    ),
                    "parameters": dict(spec.parameters),
                },
            }
            for spec in request.tools
        ]
    if request.tool_choice is not None:
        tc = request.tool_choice
        if tc.mode == "required" and len(tc.allowed) == 1:
            payload["tool_choice"] = {
                "type": "function",
                "function": {"name": tc.allowed[0]},
            }
        else:
            if tc.allowed and "tools" in payload:
                allowed_set = set(tc.allowed)
                payload["tools"] = [
                    tool
                    for tool in cast(list[dict[str, Any]], payload["tools"])
                    if cast(dict[str, Any], tool["function"])["name"] in allowed_set
                ]
            payload["tool_choice"] = tc.mode
        if tc.parallel is not None:
            payload["parallel_tool_calls"] = tc.parallel
    if request.reasoning is not None and request.reasoning.effort not in (None, "none"):
        payload["reasoning_effort"] = request.reasoning.effort
    return payload, summary


def parse_openai_chat_response(
    body: bytes, *, expected_model: str
) -> ParsedOpenAIResponse:
    """Strictly parse OpenAI Chat Completions JSON with reasoning and tool_calls support."""
    payload = json.loads(body)
    if not isinstance(payload, dict) or payload.get("model") != expected_model:
        raise OpenAIResponseValidationError()
    observed_model = expected_model
    choices = payload.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise OpenAIResponseValidationError(observed_model)
    choice = choices[0]
    if not isinstance(choice, dict) or "text" in choice:
        raise OpenAIResponseValidationError(observed_model)
    message = choice.get("message")
    allowed_msg_keys = (
        {"role", "content", "tool_calls", "refusal"}
        | _MESSAGE_NULL_ONLY_KEYS
        | _MESSAGE_REASONING_KEYS
    )
    if (
        not isinstance(message, dict)
        or message.get("role") != "assistant"
        or not set(message) <= allowed_msg_keys
    ):
        raise OpenAIResponseValidationError(observed_model)
    for key in _MESSAGE_NULL_ONLY_KEYS & set(message):
        if message[key] is not None:
            raise OpenAIResponseValidationError(observed_model)

    reasoning_parts: list[str] = []
    for key in ("reasoning_content", "reasoning"):
        if key in message and message[key] is not None:
            val = message[key]
            if not isinstance(val, str) or len(val) > MAX_OUTPUT_CHARS:
                raise OpenAIResponseValidationError(observed_model)
            if val and not reasoning_parts:
                reasoning_parts.append(val)
    reasoning = reasoning_parts[0] if reasoning_parts else None

    tool_calls: list[ProviderToolCallPart] = []
    raw_tool_calls = message.get("tool_calls")
    if raw_tool_calls is not None:
        if (
            not isinstance(raw_tool_calls, list)
            or not raw_tool_calls
            or len(raw_tool_calls) > MAX_TOOLS
        ):
            raise OpenAIResponseValidationError(observed_model)
        for item in raw_tool_calls:
            if not isinstance(item, dict) or item.get("type") != "function":
                raise OpenAIResponseValidationError(observed_model)
            call_id = item.get("id")
            func = item.get("function")
            if (
                not isinstance(call_id, str)
                or not call_id
                or len(call_id) > 256
                or not isinstance(func, dict)
            ):
                raise OpenAIResponseValidationError(observed_model)
            fn_name = func.get("name")
            raw_args = func.get("arguments")
            if not valid_tool_name(fn_name):
                raise OpenAIResponseValidationError(observed_model)
            if isinstance(raw_args, str):
                if len(raw_args.encode("utf-8")) > MAX_TOOL_ARGS_BYTES:
                    raise OpenAIResponseValidationError(observed_model)
                try:
                    parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                except json.JSONDecodeError:
                    raise OpenAIResponseValidationError(observed_model) from None
            elif isinstance(raw_args, dict):
                parsed_args = raw_args
            else:
                raise OpenAIResponseValidationError(observed_model)
            clean_args = copy_json_object(parsed_args)
            if clean_args is None:
                raise OpenAIResponseValidationError(observed_model)
            tool_calls.append(
                ProviderToolCallPart(
                    call_id=call_id, name=str(fn_name), arguments=clean_args
                )
            )

    raw_refusal = message.get("refusal")
    refusal: str | None = None
    if raw_refusal is not None:
        if (
            not isinstance(raw_refusal, str)
            or not raw_refusal
            or len(raw_refusal) > MAX_OUTPUT_CHARS
        ):
            raise OpenAIResponseValidationError(observed_model)
        refusal = raw_refusal

    raw_content = message.get("content")
    if refusal is not None and (
        tool_calls or (isinstance(raw_content, str) and raw_content != "")
    ):
        raise OpenAIResponseValidationError(observed_model)
    if raw_content is None:
        if not tool_calls and refusal is None:
            raise OpenAIResponseValidationError(observed_model)
        text = ""
    elif isinstance(raw_content, str):
        if len(raw_content) > MAX_OUTPUT_CHARS:
            raise OpenAIResponseValidationError(observed_model)
        text = raw_content
    else:
        raise OpenAIResponseValidationError(observed_model)

    raw_finish = choice.get("finish_reason")
    if raw_finish not in _OPENAI_FINISH_REASON_MAP:
        raise OpenAIResponseValidationError(observed_model)
    finish_reason = cast(FinishReason, _OPENAI_FINISH_REASON_MAP[raw_finish])
    if tool_calls and finish_reason == "stop":
        finish_reason = "tool_call"

    usage: dict[str, int] = {}
    if "usage" in payload:
        usage_payload = payload["usage"]
        if (
            not isinstance(usage_payload, dict)
            or not _USAGE_KEYS <= set(usage_payload)
            or not set(usage_payload) <= (_USAGE_KEYS | _USAGE_DETAIL_KEYS)
        ):
            raise OpenAIResponseValidationError(observed_model)
        reasoning_tokens: int | None = None
        for key in _USAGE_DETAIL_KEYS & set(usage_payload):
            detail_val = usage_payload[key]
            if detail_val is not None and not isinstance(detail_val, dict):
                raise OpenAIResponseValidationError(observed_model)
            if key == "completion_tokens_details" and isinstance(detail_val, dict):
                rt = detail_val.get("reasoning_tokens")
                if rt is not None:
                    if (
                        isinstance(rt, bool)
                        or not isinstance(rt, int)
                        or rt < 0
                        or rt > MAX_USAGE_TOKENS
                    ):
                        raise OpenAIResponseValidationError(observed_model)
                    reasoning_tokens = rt
        base_usage = {key: usage_payload[key] for key in _USAGE_KEYS}
        if any(
            not isinstance(val, int)
            or isinstance(val, bool)
            or val < 0
            or val > MAX_USAGE_TOKENS
            for val in base_usage.values()
        ):
            raise OpenAIResponseValidationError(observed_model)
        if (
            base_usage["total_tokens"]
            != base_usage["prompt_tokens"] + base_usage["completion_tokens"]
        ):
            raise OpenAIResponseValidationError(observed_model)
        usage = {
            "input_tokens": base_usage["prompt_tokens"],
            "output_tokens": base_usage["completion_tokens"],
            "total_tokens": base_usage["total_tokens"],
        }
        if reasoning_tokens is not None:
            usage["reasoning_tokens"] = reasoning_tokens

    return ParsedOpenAIResponse(
        text=text,
        usage=usage,
        observed_model=observed_model,
        reasoning=reasoning,
        tool_calls=tuple(tool_calls),
        finish_reason=finish_reason,
        refusal=refusal,
    )
