# summary: "Translates between dspy.lm15 requests/responses and DSPx-owned rich provider contracts."
# read_when:
#   - "Changing dspy.lm15 request validation, pre-effect rejections, or response part assembly."

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

from .lm15_parts import (
    ALLOWED_FINISH_REASONS,
    ALLOWED_REASONING_EFFORTS,
    ALLOWED_TOOL_CHOICE_MODES,
    MAX_OUTPUT_CHARS,
    MAX_TOOLS,
    MAX_TOTAL_MEDIA_BYTES,
    FinishReason,
    MediaKind,
    ProviderContentSummary,
    ProviderMediaPart,
    ProviderReasoningConfig,
    ProviderRefusalPart,
    ProviderRichMessage,
    ProviderThinkingPart,
    ProviderToolCallPart,
    ProviderToolChoice,
    ProviderToolResultPart,
    ProviderToolSpec,
    copy_json_object,
    valid_tool_name,
    validate_inline_media,
)

if TYPE_CHECKING:
    from .provider_contract import (
        ProviderMessage,
        ProviderRequest,
        ProviderResult,
        ProviderTextPart,
    )


def lm15_request_to_provider(
    request: Any,
    *,
    expected_model: str,
    provider_name: str,
    allow_tools: bool,
    allow_reasoning: bool,
    allow_multimodal: bool,
) -> tuple[ProviderRequest, ProviderContentSummary]:
    """Translate one dspy.lm15.Request into a DSPx-owned ProviderRequest with fail-closed checks."""
    from dspy.lm15 import (
        AudioPart as LMAudioPart,
        DocumentPart as LMDocumentPart,
        FunctionTool as LMFunctionTool,
        ImagePart as LMImagePart,
        Reasoning as LMReasoning,
        TextPart as LMTextPart,
        ThinkingPart as LMThinkingPart,
        ToolCallPart as LMToolCallPart,
        ToolChoice as LMToolChoice,
        ToolResultPart as LMToolResultPart,
        UnsupportedFeatureError as LMUnsupportedFeatureError,
    )
    from .provider_contract import ProviderMessage, ProviderRequest, ProviderTextPart

    issues: list[str] = []
    if request.model != expected_model:
        issues.append("model")

    tools: list[ProviderToolSpec] = []
    if request.tools:
        if not allow_tools:
            issues.append("tools")
        elif len(request.tools) > MAX_TOOLS:
            issues.append("tools:budget")
        else:
            for tool in request.tools:
                if not isinstance(tool, LMFunctionTool):
                    issues.append(
                        f"tool_type:{getattr(tool, 'type', type(tool).__name__)}"
                    )
                    continue
                params = copy_json_object(tool.parameters)
                if not valid_tool_name(tool.name) or params is None:
                    issues.append("tool_spec")
                    continue
                desc = tool.description
                if desc is not None and (
                    not isinstance(desc, str) or len(desc) > 16_384
                ):
                    issues.append("tool_spec")
                    continue
                tools.append(
                    ProviderToolSpec(
                        name=tool.name, description=desc, parameters=params
                    )
                )

    config = request.config
    disallowed_config = (
        config.temperature,
        config.max_tokens,
        config.top_p,
        config.top_k,
        config.response_format,
        config.cache,
        config.seed,
        config.frequency_penalty,
        config.presence_penalty,
        config.service_tier,
        config.user_id,
        config.store,
        config.logprobs,
        config.probabilities,
        config.extensions,
    )
    if any(value is not None for value in disallowed_config) or bool(config.stop):
        issues.append("generation_config")

    tool_choice: ProviderToolChoice | None = None
    if config.tool_choice is not None:
        if not allow_tools:
            issues.append("tool_choice")
        elif not isinstance(config.tool_choice, LMToolChoice):
            issues.append("tool_choice")
        elif config.tool_choice.mode not in ALLOWED_TOOL_CHOICE_MODES:
            issues.append("tool_choice")
        elif config.tool_choice.mode == "none" and (
            config.tool_choice.allowed or config.tool_choice.parallel is not None
        ):
            issues.append("tool_choice")
        elif any(not valid_tool_name(name) for name in config.tool_choice.allowed):
            issues.append("tool_choice")
        elif config.tool_choice.parallel is not None and not isinstance(
            config.tool_choice.parallel, bool
        ):
            issues.append("tool_choice")
        else:
            tool_choice = ProviderToolChoice(
                mode=cast(
                    Literal["auto", "none", "required"],
                    config.tool_choice.mode,
                ),
                allowed=tuple(config.tool_choice.allowed),
                parallel=config.tool_choice.parallel,
            )

    reasoning_cfg: ProviderReasoningConfig | None = None
    if config.reasoning is not None:
        if not allow_reasoning:
            issues.append("reasoning")
        elif not isinstance(config.reasoning, LMReasoning):
            issues.append("reasoning")
        elif (
            config.reasoning.effort is not None
            and config.reasoning.effort not in ALLOWED_REASONING_EFFORTS
        ):
            issues.append("reasoning")
        elif config.reasoning.thinking_budget is not None and (
            isinstance(config.reasoning.thinking_budget, bool)
            or not isinstance(config.reasoning.thinking_budget, int)
            or config.reasoning.thinking_budget < 0
        ):
            issues.append("reasoning")
        else:
            reasoning_cfg = ProviderReasoningConfig(
                effort=cast(
                    Literal["none", "minimal", "low", "medium", "high", "xhigh"] | None,
                    config.reasoning.effort,
                ),
                thinking_budget=config.reasoning.thinking_budget,
                summary=config.reasoning.summary,
            )

    part_counts: dict[str, int] = {}
    media_digests: list[dict[str, object]] = []
    total_media_bytes = 0
    messages: list[ProviderMessage | ProviderRichMessage] = []

    def bump(kind: str) -> None:
        part_counts[kind] = part_counts.get(kind, 0) + 1

    if request.system is not None:
        if isinstance(request.system, str):
            bump("text")
            messages.append(ProviderMessage(role="system", text=request.system))
        elif isinstance(request.system, tuple):
            sys_parts: list[str] = []
            for part in request.system:
                if not isinstance(part, LMTextPart):
                    issues.append(
                        f"system_part:{getattr(part, 'type', type(part).__name__)}"
                    )
                    continue
                bump("text")
                sys_parts.append(part.text)
            messages.append(ProviderMessage(role="system", text="".join(sys_parts)))
        else:
            issues.append("system_prompt")

    for message in request.messages:
        raw_role = message.role
        if raw_role not in {"system", "developer", "user", "assistant", "tool"}:
            issues.append(f"message_role:{raw_role}")
            continue
        if raw_role == "tool" and not allow_tools:
            issues.append("message_role:tool")
            continue
        if not message.parts:
            issues.append("empty_message_parts")
            continue

        role = cast(
            Literal["system", "user", "assistant", "tool"],
            "system" if raw_role == "developer" else raw_role,
        )
        converted: list[Any] = []
        text_only = role in {"system", "user", "assistant"}

        for part in message.parts:
            if isinstance(part, LMTextPart):
                bump("text")
                converted.append(ProviderTextPart(text=part.text))
            elif isinstance(part, LMThinkingPart):
                if role != "assistant":
                    issues.append("message_part:thinking")
                    continue
                text_only = False
                bump("thinking")
                converted.append(ProviderThinkingPart(text=part.text))
            elif isinstance(part, LMToolCallPart):
                if not allow_tools or role != "assistant":
                    issues.append("message_part:tool_call")
                    continue
                args = copy_json_object(part.input)
                if (
                    not isinstance(part.id, str)
                    or not part.id
                    or not valid_tool_name(part.name)
                    or args is None
                ):
                    issues.append("message_part:tool_call")
                    continue
                text_only = False
                bump("tool_call")
                converted.append(
                    ProviderToolCallPart(
                        call_id=part.id, name=part.name, arguments=args
                    )
                )
            elif isinstance(part, LMToolResultPart):
                if not allow_tools or role != "tool":
                    issues.append("message_part:tool_result")
                    continue
                if not isinstance(part.id, str) or not part.id or not part.content:
                    issues.append("message_part:tool_result")
                    continue
                res_parts: list[ProviderTextPart | ProviderMediaPart] = []
                for sub in part.content:
                    if isinstance(sub, LMTextPart):
                        res_parts.append(ProviderTextPart(text=sub.text))
                    elif isinstance(sub, LMImagePart) and allow_multimodal:
                        media = validate_inline_media(
                            kind="image",
                            media_type=sub.media_type,
                            data=sub.data,
                            url=sub.url,
                            path=sub.path,
                            file_id=sub.file_id,
                            detail=sub.detail,
                        )
                        if media is None:
                            issues.append("tool_result_part:image")
                            continue
                        total_media_bytes += media.byte_count
                        res_parts.append(media)
                        media_digests.append(
                            {
                                "kind": media.kind,
                                "media_type": media.media_type,
                                "byte_count": media.byte_count,
                                "sha256": media.sha256,
                            }
                        )
                    else:
                        issues.append(
                            f"tool_result_part:{getattr(sub, 'type', type(sub).__name__)}"
                        )
                text_only = False
                bump("tool_result")
                converted.append(
                    ProviderToolResultPart(
                        call_id=part.id,
                        content=tuple(res_parts),
                        name=part.name,
                        is_error=bool(part.is_error),
                    )
                )
            elif isinstance(part, (LMImagePart, LMAudioPart, LMDocumentPart)):
                kind: MediaKind = (
                    "image"
                    if isinstance(part, LMImagePart)
                    else ("audio" if isinstance(part, LMAudioPart) else "document")
                )
                if not allow_multimodal or role != "user":
                    issues.append(f"message_part:{kind}")
                    continue
                media = validate_inline_media(
                    kind=kind,
                    media_type=part.media_type,
                    data=part.data,
                    url=part.url,
                    path=part.path,
                    file_id=part.file_id,
                    detail=getattr(part, "detail", None),
                )
                if media is None:
                    issues.append(f"message_part:{kind}")
                    continue
                total_media_bytes += media.byte_count
                text_only = False
                bump(kind)
                converted.append(media)
                media_digests.append(
                    {
                        "kind": media.kind,
                        "media_type": media.media_type,
                        "byte_count": media.byte_count,
                        "sha256": media.sha256,
                    }
                )
            else:
                issues.append(
                    f"message_part:{getattr(part, 'type', type(part).__name__)}"
                )

        if total_media_bytes > MAX_TOTAL_MEDIA_BYTES:
            issues.append("media_budget")

        if text_only:
            messages.append(
                ProviderMessage(
                    role=role,
                    text="".join(cast(ProviderTextPart, p).text for p in converted),
                )
            )
        else:
            messages.append(ProviderRichMessage(role=role, parts=tuple(converted)))

    if issues:
        unique_issues = list(dict.fromkeys(issues))
        raise LMUnsupportedFeatureError(
            "DSPx typed provider request contains unsupported features",
            feature=",".join(unique_issues),
            provider=provider_name,
        )

    provider_request = ProviderRequest(
        model=expected_model,
        messages=tuple(messages),
        tools=tuple(tools),
        tool_choice=tool_choice,
        reasoning=reasoning_cfg,
    )
    summary = ProviderContentSummary(
        request_part_counts=part_counts,
        tool_count=len(tools),
        reasoning_requested=(
            reasoning_cfg is not None and reasoning_cfg.effort != "none"
        ),
        multimodal_digests=tuple(media_digests[:32]),
    )
    return provider_request, summary


def build_lm15_response_parts(
    result: ProviderResult,
) -> tuple[tuple[Any, ...], FinishReason, dict[str, int]]:
    """Build validated dspy.lm15 message parts from a DSPx ProviderResult."""
    from dspy.lm15 import (
        RefusalPart as LMRefusalPart,
        TextPart as LMTextPart,
        ThinkingPart as LMThinkingPart,
        ToolCallPart as LMToolCallPart,
    )

    parts: list[Any] = []
    counts: dict[str, int] = {}

    if result.reasoning is not None:
        if (
            not isinstance(result.reasoning, str)
            or len(result.reasoning) > MAX_OUTPUT_CHARS
        ):
            raise ValueError("provider result reasoning is invalid")
        if result.reasoning:
            parts.append(LMThinkingPart(text=result.reasoning))
            counts["thinking"] = counts.get("thinking", 0) + 1

    if result.text or (not result.tool_calls and not result.parts):
        parts.append(LMTextPart(text=result.text))
        counts["text"] = counts.get("text", 0) + 1

    for call in result.tool_calls:
        if (
            type(call) is not ProviderToolCallPart
            or not isinstance(call.call_id, str)
            or not call.call_id
            or not valid_tool_name(call.name)
        ):
            raise ValueError("provider result tool call is invalid")
        args = copy_json_object(call.arguments)
        if args is None:
            raise ValueError("provider result tool call arguments are invalid")
        parts.append(LMToolCallPart(id=call.call_id, name=call.name, input=args))
        counts["tool_call"] = counts.get("tool_call", 0) + 1

    for extra in result.parts:
        if type(extra) is ProviderRefusalPart:
            if not isinstance(extra.text, str) or len(extra.text) > MAX_OUTPUT_CHARS:
                raise ValueError("provider result refusal is invalid")
            parts.append(LMRefusalPart(text=extra.text))
            counts["refusal"] = counts.get("refusal", 0) + 1
        elif type(extra) is ProviderThinkingPart:
            if not isinstance(extra.text, str) or len(extra.text) > MAX_OUTPUT_CHARS:
                raise ValueError("provider result thinking part is invalid")
            parts.append(LMThinkingPart(text=extra.text))
            counts["thinking"] = counts.get("thinking", 0) + 1
        else:
            raise ValueError("provider result contains an unsupported extra part")

    finish_reason = result.finish_reason
    if finish_reason not in ALLOWED_FINISH_REASONS:
        raise ValueError("provider result finish_reason is invalid")
    if result.tool_calls and finish_reason == "stop":
        finish_reason = "tool_call"
    return tuple(parts), finish_reason, counts
