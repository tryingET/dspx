# summary: "Verifies Wave 3 DSPy 3.5 XMLAdapter, native dspy.Reasoning, rich lm15 tools/multimodal parts, and receipts."
# read_when:
#   - "Changing DSPxXMLAdapter, native dspy.Reasoning, lm15 tool calling, inline multimodal parts, or lm15 receipts."

from __future__ import annotations

import base64
from collections.abc import Iterator
import json
from pathlib import Path
from typing import Any, cast

import dspy
from dspy.lm15 import (
    AudioPart as LMAudioPart,
    BuiltinTool as LMBuiltinTool,
    Config as LMConfig,
    DocumentPart as LMDocumentPart,
    FunctionTool as LMFunctionTool,
    ImagePart as LMImagePart,
    Message as LMMessage,
    Reasoning as LMReasoning,
    RefusalPart as LMRefusalPart,
    Request as LMRequest,
    TextPart as LMTextPart,
    ThinkingPart as LMThinkingPart,
    ToolCallPart as LMToolCallPart,
    ToolChoice as LMToolChoice,
    ToolResultPart as LMToolResultPart,
    UnsupportedFeatureError as LMUnsupportedFeatureError,
    VideoPart as LMVideoPart,
)
import httpx
import pytest

from dspx.dspy_adapter import (
    build_lm15_receipt_context,
    default_dspy_adapter,
    extract_reasoning_summary,
    resolve_dspy_adapter,
    serialize_reasoning_field,
)
from dspx.dspy_typed_lm import DSPxLM15Engine, DSPyTypedLMAdapter
from dspx.lm15_parts import ProviderToolCallPart, validate_inline_media
from dspx.openai_compatible_provider import OpenAICompatibleProvider
from dspx.provider_registry import (
    capabilities as registry_capabilities,
    create,
    create_configured,
    create_soma,
)
from dspx.provider_runtime import (
    provider_lm15_evidence_from_instance,
    provider_metadata_from_instance,
)
from dspx.run_receipts import build_run_receipt
from dspx.stub_provider import StubProvider

_UNSUPPORTED_ERRORS = (dspy.LMUnsupportedFeatureError, LMUnsupportedFeatureError)
_PNG_BYTES = b"\x89PNG\r\n\x1a\nsynthetic-wave3-png-bytes"
_PNG_B64 = base64.b64encode(_PNG_BYTES).decode("ascii")
_WAV_BYTES = b"RIFF\x00\x00\x00\x00WAVEfmt synthetic-wave3-audio"
_WAV_B64 = base64.b64encode(_WAV_BYTES).decode("ascii")
_PDF_BYTES = b"%PDF-1.4\n%synthetic-wave3-document\n"
_PDF_B64 = base64.b64encode(_PDF_BYTES).decode("ascii")


@pytest.fixture(autouse=True)
def _disable_dspy_cache() -> Iterator[None]:
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
    yield
    dspy.configure_cache(enable_disk_cache=True, enable_memory_cache=True)


def _error_features(exc: BaseException) -> list[str]:
    cause = getattr(exc, "__cause__", None)
    feature = (
        getattr(cause, "feature", None) if cause is not None else None
    ) or getattr(exc, "feature", None)
    if isinstance(feature, str) and feature:
        return [item for item in feature.split(",") if item]
    return []


def test_dspx_xml_adapter_is_default_and_selector_resolves_explicit_modes() -> None:
    adapter = default_dspy_adapter()
    assert isinstance(adapter, dspy.XMLAdapter)
    assert type(adapter).__name__ == "DSPxXMLAdapter"
    assert adapter.use_native_function_calling is True
    assert adapter.use_json_adapter_fallback is True

    assert isinstance(resolve_dspy_adapter(None), dspy.XMLAdapter)
    assert isinstance(resolve_dspy_adapter("xml"), dspy.XMLAdapter)
    assert isinstance(resolve_dspy_adapter("chat"), dspy.ChatAdapter)
    assert type(resolve_dspy_adapter("json")).__name__ == "DSPxJSONAdapter"
    with pytest.raises(ValueError, match="unsupported DSPx adapter"):
        resolve_dspy_adapter("legacy_yaml")


def test_dspx_xml_adapter_formats_xml_and_parses_plan_reasoning_and_json_fallback() -> (
    None
):
    cot = dspy.ChainOfThought("question -> answer")
    adapter = default_dspy_adapter()

    seen_prompts: list[str] = []

    def _capture_run(response_text: str) -> tuple[dspy.Prediction, int]:
        provider = StubProvider(explicit_response_text=response_text)
        real_invoke = provider.invoke

        def _spy(request: Any) -> Any:
            seen_prompts.append(
                "".join(getattr(m, "text", "") for m in request.messages)
            )
            return real_invoke(request)

        vars(provider)["invoke"] = _spy
        lm = DSPyTypedLMAdapter(provider, cache=False)
        with dspy.context(lm=lm, adapter=adapter):
            pred = cot(question="What is 2 + 2?")
        return pred, provider.attempt_total

    pred_plan, attempts_plan = _capture_run(
        "<plan>\nadd\n</plan>\n<answer>\n4\n</answer>"
    )
    assert pred_plan.answer == "4"
    assert str(pred_plan.reasoning) == "add"
    assert attempts_plan == 1
    assert "<answer>" in seen_prompts[0]
    assert "[[ ## answer ## ]]" not in seen_prompts[0]

    pred_legacy_tag, attempts_legacy = _capture_run(
        "<reasoning>\nadd\n</reasoning>\n<answer>\n4\n</answer>"
    )
    assert pred_legacy_tag.answer == "4"
    assert str(pred_legacy_tag.reasoning) == "add"
    assert attempts_legacy == 1

    pred_json, attempts_json = _capture_run(json.dumps({"plan": "add", "answer": "4"}))
    assert pred_json.answer == "4"
    assert str(pred_json.reasoning) == "add"
    assert attempts_json == 2


def test_native_dspy_reasoning_with_stub_provider_and_chain_of_thought() -> None:
    provider = StubProvider(
        explicit_reasoning="Multiply 6 by 7 to obtain 42.",
        explicit_response_text="<answer>\n42\n</answer>",
        supports_reasoning=True,
    )
    lm = DSPyTypedLMAdapter(provider, cache=False, enable_reasoning=True)
    assert isinstance(lm.engine, DSPxLM15Engine)
    assert lm.supports_reasoning is True
    assert "reasoning_effort" in lm.engine.supported_params

    direct = lm(
        LMRequest(
            model=provider.model,
            messages=(LMMessage(role="user", parts=(LMTextPart(text="6*7"),)),),
            config=LMConfig(reasoning=LMReasoning(effort="medium", summary="auto")),
        )
    )
    thinking_parts = [p for p in direct.message.parts if isinstance(p, LMThinkingPart)]
    assert len(thinking_parts) == 1
    assert thinking_parts[0].text == "Multiply 6 by 7 to obtain 42."
    parsed_reasoning = dspy.Reasoning.parse_lm_response(direct)
    assert isinstance(parsed_reasoning, dspy.Reasoning)
    assert parsed_reasoning.content == "Multiply 6 by 7 to obtain 42."

    with dspy.context(lm=lm, adapter=default_dspy_adapter()):
        pred = dspy.ChainOfThought("question -> answer")(question="What is 6 * 7?")
    assert pred.answer == "42"
    assert isinstance(pred.reasoning, dspy.Reasoning)
    assert pred.reasoning.content == "Multiply 6 by 7 to obtain 42."
    assert serialize_reasoning_field(pred.reasoning) == "Multiply 6 by 7 to obtain 42."

    summary = extract_reasoning_summary(pred, lm=lm)
    assert summary == {
        "present": True,
        "is_dspy_reasoning": True,
        "source": "native_thinking",
        "char_count": len("Multiply 6 by 7 to obtain 42."),
    }
    assert "Multiply 6 by 7" not in json.dumps(summary)
    assert provider.content_summaries[-1].reasoning_requested is True


def test_openai_compatible_native_reasoning_effort_tokens_and_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    seen_payloads: list[dict[str, Any]] = []
    mode = {"case": "reasoning_content"}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if mode["case"] == "reasoning_content":
            return httpx.Response(
                200,
                json={
                    "model": "soma-reasoner",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "reasoning_content": "First step, then answer.",
                                "content": "<answer>ok</answer>",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 11,
                        "completion_tokens": 19,
                        "total_tokens": 30,
                        "completion_tokens_details": {"reasoning_tokens": 12},
                    },
                },
                request=request,
            )
        if mode["case"] == "reasoning_field":
            return httpx.Response(
                200,
                json={
                    "model": "soma-reasoner",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "reasoning": "OpenRouter-style reasoning trace.",
                                "content": "<answer>ok2</answer>",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 5,
                        "completion_tokens": 9,
                        "total_tokens": 14,
                    },
                },
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "model": "soma-reasoner",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "refusal": "Policy declined request.",
                        },
                        "finish_reason": "content_filter",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 3,
                    "total_tokens": 7,
                },
            },
            request=request,
        )

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model="soma-reasoner",
        supports_reasoning=True,
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False, enable_reasoning=True)
    try:
        resp1 = lm(
            LMRequest(
                model="soma-reasoner",
                messages=(LMMessage(role="user", parts=(LMTextPart(text="solve"),)),),
                config=LMConfig(reasoning=LMReasoning(effort="high", summary="auto")),
            )
        )
        assert seen_payloads[0]["reasoning_effort"] == "high"
        assert resp1.usage is not None
        assert resp1.usage.reasoning_tokens == 12
        assert any(
            isinstance(p, LMThinkingPart) and p.text == "First step, then answer."
            for p in resp1.message.parts
        )

        mode["case"] = "reasoning_field"
        resp2 = lm(
            LMRequest(
                model="soma-reasoner",
                messages=(LMMessage(role="user", parts=(LMTextPart(text="solve2"),)),),
                config=LMConfig(reasoning=LMReasoning(effort="low")),
            )
        )
        assert seen_payloads[1]["reasoning_effort"] == "low"
        assert any(
            isinstance(p, LMThinkingPart)
            and p.text == "OpenRouter-style reasoning trace."
            for p in resp2.message.parts
        )

        mode["case"] = "refusal"
        resp3 = lm(
            LMRequest(
                model="soma-reasoner",
                messages=(LMMessage(role="user", parts=(LMTextPart(text="blocked"),)),),
            )
        )
        assert resp3.finish_reason == "content_filter"
        assert any(
            isinstance(p, LMRefusalPart) and p.text == "Policy declined request."
            for p in resp3.message.parts
        )
    finally:
        provider.close()


def test_reasoning_request_rejected_pre_effect_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    dispatched = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal dispatched
        dispatched += 1
        return httpx.Response(200, json={}, request=request)

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model="local-text",
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False, enable_reasoning=False)
    try:
        with pytest.raises(_UNSUPPORTED_ERRORS) as exc_info:
            lm(
                LMRequest(
                    model="local-text",
                    messages=(LMMessage(role="user", parts=(LMTextPart(text="hi"),)),),
                    config=LMConfig(reasoning=LMReasoning(effort="medium")),
                )
            )
        assert _error_features(exc_info.value) == ["reasoning"]
        assert dispatched == 0
        assert provider.attempt_total == 0
    finally:
        provider.close()


def test_openai_compatible_native_tool_calling_and_multimodal_tool_result_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    seen_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if len(seen_payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "model": "soma-tools",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_weather_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_weather",
                                            "arguments": json.dumps({"city": "Munich"}),
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 20,
                        "completion_tokens": 10,
                        "total_tokens": 30,
                    },
                },
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "model": "soma-tools",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Munich is 18C and sunny.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 40,
                    "completion_tokens": 8,
                    "total_tokens": 48,
                },
            },
            request=request,
        )

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model="soma-tools",
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False)
    weather_tool = LMFunctionTool(
        name="lookup_weather",
        description="Look up current weather by city.",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    )
    try:
        turn1 = lm(
            LMRequest(
                model="soma-tools",
                messages=(
                    LMMessage(
                        role="user", parts=(LMTextPart(text="Weather in Munich?"),)
                    ),
                ),
                tools=(weather_tool,),
                config=LMConfig(
                    tool_choice=LMToolChoice(
                        mode="required",
                        allowed=("lookup_weather",),
                        parallel=False,
                    )
                ),
            )
        )
        assert turn1.finish_reason == "tool_call"
        tool_calls = [p for p in turn1.message.parts if isinstance(p, LMToolCallPart)]
        assert len(tool_calls) == 1
        assert tool_calls[0].id == "call_weather_1"
        assert tool_calls[0].name == "lookup_weather"
        assert tool_calls[0].input == {"city": "Munich"}

        assert seen_payloads[0]["tools"] == [
            {
                "type": "function",
                "function": {
                    "name": "lookup_weather",
                    "description": "Look up current weather by city.",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                },
            }
        ]
        assert seen_payloads[0]["tool_choice"] == {
            "type": "function",
            "function": {"name": "lookup_weather"},
        }
        assert seen_payloads[0]["parallel_tool_calls"] is False

        turn2 = lm(
            LMRequest(
                model="soma-tools",
                messages=(
                    LMMessage(
                        role="user", parts=(LMTextPart(text="Weather in Munich?"),)
                    ),
                    LMMessage(role="assistant", parts=(tool_calls[0],)),
                    LMMessage(
                        role="tool",
                        parts=(
                            LMToolResultPart(
                                id="call_weather_1",
                                name="lookup_weather",
                                content=(
                                    LMTextPart(text="18C sunny"),
                                    LMImagePart(data=_PNG_B64, media_type="image/png"),
                                ),
                            ),
                        ),
                    ),
                ),
                tools=(weather_tool,),
            )
        )
        assert turn2.finish_reason == "stop"
        assert turn2.text == "Munich is 18C and sunny."
        wire_messages = seen_payloads[1]["messages"]
        assert wire_messages[1]["role"] == "assistant"
        assert wire_messages[1]["tool_calls"][0]["id"] == "call_weather_1"
        assert wire_messages[2]["role"] == "tool"
        assert wire_messages[2]["tool_call_id"] == "call_weather_1"
        assert wire_messages[2]["content"] == [
            {"type": "text", "text": "18C sunny"},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{_PNG_B64}"},
            },
        ]
        assert provider.content_summaries[-1].tool_count == 1
        assert provider.content_summaries[-1].request_part_counts["tool_result"] == 1
    finally:
        provider.close()


def test_dspx_xml_adapter_native_function_calling_with_dspy_tool_calls() -> None:
    def lookup_ticket(ticket_id: str) -> str:
        """Look up ticket details."""
        return f"ticket:{ticket_id}"

    class TriageWithTools(dspy.Signature):
        """Decide which tool to invoke."""

        request_text: str = dspy.InputField()
        tools: list[dspy.Tool] = dspy.InputField()
        outputs: dspy.ToolCalls = dspy.OutputField()

    provider = StubProvider(
        explicit_response_text="",
        explicit_tool_calls=(
            ProviderToolCallPart(
                call_id="call_stub_1",
                name="lookup_ticket",
                arguments={"ticket_id": "T-42"},
            ),
        ),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False)
    assert lm.supports_function_calling is True

    with dspy.context(lm=lm, adapter=default_dspy_adapter()):
        pred = dspy.Predict(TriageWithTools)(
            request_text="Check T-42",
            tools=[dspy.Tool(lookup_ticket)],
        )
    assert isinstance(pred.outputs, dspy.ToolCalls)
    assert len(pred.outputs.tool_calls) == 1
    assert pred.outputs.tool_calls[0].name == "lookup_ticket"
    assert pred.outputs.tool_calls[0].args == {"ticket_id": "T-42"}


def test_rich_inline_multimodal_parts_end_to_end_via_xml_adapter_and_openai_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    seen_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "soma-vl",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "<summary>\nall three received\n</summary>",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 6,
                    "total_tokens": 56,
                },
            },
            request=request,
        )

    class MultiModalSig(dspy.Signature):
        """Summarize image, audio, and pdf inputs."""

        shot: dspy.Image = dspy.InputField()
        clip: dspy.Audio = dspy.InputField()
        doc: dspy.File = dspy.InputField()
        summary: str = dspy.OutputField()

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model="soma-vl",
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False)
    try:
        with dspy.context(lm=lm, adapter=default_dspy_adapter()):
            pred = dspy.Predict(MultiModalSig)(
                shot=dspy.Image(f"data:image/png;base64,{_PNG_B64}"),
                clip=dspy.Audio(data=_WAV_B64, audio_format="wav"),
                doc=dspy.File.from_bytes(
                    _PDF_BYTES, filename="spec.pdf", mime_type="application/pdf"
                ),
            )
        assert pred.summary == "all three received"
        user_msg = [m for m in seen_payloads[0]["messages"] if m["role"] == "user"][-1]
        part_types = {
            part["type"] for part in user_msg["content"] if isinstance(part, dict)
        }
        assert {"text", "image_url", "input_audio", "file"} <= part_types

        summary = provider.content_summaries[-1]
        assert summary.request_part_counts["image"] == 1
        assert summary.request_part_counts["audio"] == 1
        assert summary.request_part_counts["document"] == 1
        assert len(summary.multimodal_digests) == 3
        serialized_summary = json.dumps(summary.to_dict(), sort_keys=True)
        assert _PNG_B64 not in serialized_summary
        assert _WAV_B64 not in serialized_summary
        assert _PDF_B64 not in serialized_summary
    finally:
        provider.close()


def test_opt_in_stub_multimodal_is_secret_free_and_records_digests() -> None:
    provider = StubProvider()
    lm = DSPyTypedLMAdapter(provider, cache=False, enable_multimodal=True)
    response = lm(
        LMRequest(
            model=provider.model,
            messages=(
                LMMessage(
                    role="user",
                    parts=(
                        LMTextPart(text="inspect"),
                        LMImagePart(data=_PNG_B64, media_type="image/png"),
                        LMAudioPart(data=_WAV_B64, media_type="audio/wav"),
                        LMDocumentPart(data=_PDF_B64, media_type="application/pdf"),
                    ),
                ),
            ),
        )
    )
    assert response.text.startswith("stub: inspect")
    assert _PNG_B64 not in response.text
    assert _WAV_B64 not in response.text
    assert _PDF_B64 not in response.text
    assert len(provider.content_summaries) == 1
    assert len(provider.content_summaries[0].multimodal_digests) == 3


@pytest.mark.parametrize(
    "bad_part,expected_feature",
    [
        (LMImagePart(url="https://example.com/x.png"), "message_part:image"),
        (LMImagePart(file_id="file-123"), "message_part:image"),
        (LMDocumentPart(url="https://example.com/a.pdf"), "message_part:document"),
        (
            LMDocumentPart(data=_PDF_B64, media_type="application/x-msdownload"),
            "message_part:document",
        ),
        (
            LMImagePart(data=_PNG_B64, media_type="image/svg+xml"),
            "message_part:image",
        ),
        (LMVideoPart(url="https://example.com/v.mp4"), "message_part:video"),
    ],
)
def test_unsafe_or_remote_media_parts_reject_pre_effect(
    bad_part: Any,
    expected_feature: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        validate_inline_media(
            kind="image",
            media_type="image/png",
            data="!!!not-base64!!!",
            url=None,
            path=None,
            file_id=None,
        )
        is None
    )
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    dispatched = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal dispatched
        dispatched += 1
        return httpx.Response(200, json={}, request=request)

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model="soma-vl",
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False, enable_multimodal=True)
    try:
        with pytest.raises(_UNSUPPORTED_ERRORS) as exc_info:
            lm(
                LMRequest(
                    model="soma-vl",
                    messages=(LMMessage(role="user", parts=(bad_part,)),),
                )
            )
        assert expected_feature in _error_features(exc_info.value)
        assert dispatched == 0
        assert provider.attempt_total == 0
    finally:
        provider.close()


def test_multimodal_and_tools_reject_pre_effect_when_disabled() -> None:
    provider = StubProvider()
    lm = DSPyTypedLMAdapter(
        provider, cache=False, enable_tools=False, enable_multimodal=False
    )
    with pytest.raises(_UNSUPPORTED_ERRORS) as tool_exc:
        lm(
            LMRequest(
                model=provider.model,
                messages=(LMMessage(role="user", parts=(LMTextPart(text="hi"),)),),
                tools=(LMFunctionTool(name="x"),),
            )
        )
    assert "tools" in _error_features(tool_exc.value)

    with pytest.raises(_UNSUPPORTED_ERRORS) as builtin_exc:
        DSPyTypedLMAdapter(provider, cache=False)(
            LMRequest(
                model=provider.model,
                messages=(LMMessage(role="user", parts=(LMTextPart(text="hi"),)),),
                tools=(LMBuiltinTool(name="web_search"),),
            )
        )
    assert "tool_type:builtin" in _error_features(builtin_exc.value)
    assert provider.attempt_total == 0


def test_image_custody_lm_remains_strictly_isolated_from_rich_wave3_flags() -> None:
    class _CustodyBoundProvider:
        model = "soma-vision"
        image_session = object()
        supports_native_reasoning = True

        def invoke(self, request: Any) -> Any:
            raise AssertionError("not invoked")

        def dump_state(self) -> dict[str, object]:
            return {"kind": "custody-bound"}

    lm = DSPyTypedLMAdapter(
        _CustodyBoundProvider(),
        cache=False,
        enable_tools=True,
        enable_reasoning=True,
        enable_multimodal=True,
    )
    assert lm.enable_tools is False
    assert lm.enable_reasoning is False
    assert lm.enable_multimodal is False
    assert lm.supports_function_calling is False
    assert lm.supports_reasoning is False
    engine = cast(Any, lm.engine)
    assert engine.supported_params == frozenset()
    assert engine.supported_tool_result_media == frozenset()


def test_registry_metadata_and_run_receipt_lm15_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_ENABLE_REASONING", "1")
    monkeypatch.setenv("DSPX_OPENAI_COMPAT_MODEL", "soma-reasoner")
    monkeypatch.setenv("DSPX_OPENAI_COMPAT_API_BASE", "http://127.0.0.1:1200/v1")

    stub_caps = registry_capabilities("stub")
    assert stub_caps.structured_output_format == "xml"
    assert stub_caps.supports_tools is True
    assert stub_caps.supports_vision is False

    oa_caps = registry_capabilities("openai-compatible")
    assert oa_caps.structured_output_format == "xml"
    assert oa_caps.supports_vision is True
    assert oa_caps.supports_audio is True
    assert oa_caps.supports_documents is True

    soma_lm = create_soma(enable_reasoning=True)
    configured_lm = create_configured("openai-compatible")
    stub_lm = create("stub")
    try:
        assert configured_lm.supports_reasoning is True
        meta = provider_metadata_from_instance("openai-compatible", soma_lm)
        assert meta["capabilities"] == {
            "supports_tools": True,
            "code_exec": False,
            "json_mode": False,
            "multi_turn": True,
            "structured_output_format": "xml",
            "supports_vision": True,
            "supports_audio": True,
            "supports_documents": True,
            "supports_reasoning": True,
        }
        stub_meta = provider_metadata_from_instance("stub", stub_lm)
        assert stub_meta["capabilities"]["supports_vision"] is False
        assert stub_meta["capabilities"]["supports_tools"] is True

        adapter = default_dspy_adapter()
        lm15_evidence = provider_lm15_evidence_from_instance(soma_lm, adapter=adapter)
        assert lm15_evidence["schema_version"] == "dspx-lm15-receipt-v1"
        assert lm15_evidence["adapter_class"] == "DSPxXMLAdapter"
        assert lm15_evidence["native_function_calling"] is True
        assert lm15_evidence["engine_capabilities"]["supports_reasoning"] is True
        assert lm15_evidence["engine_capabilities"]["supports_multimodal"] is True

        receipt = build_run_receipt(
            run_kind="program_runtime_episode",
            output_path=tmp_path / "runtime_episode.json",
            output_hash="a" * 64,
            template_version="program-runtime-v1",
            cache_key=None,
            cache_file=None,
            cache_enabled=False,
            lm15_context=build_lm15_receipt_context(lm=soma_lm, adapter=adapter),
        )
        assert receipt["lm15_context"]["schema_version"] == "dspx-lm15-receipt-v1"
        assert receipt["lm15_context"]["adapter_class"] == "DSPxXMLAdapter"
    finally:
        cast(Any, soma_lm.provider).close()
        cast(Any, configured_lm.provider).close()


def test_cached_adapter_enforces_capability_flags_before_cache_lookup() -> None:
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=True)
    try:
        # Warm memory cache with multimodal, tools, and reasoning enabled.
        img_req = LMRequest(
            model="stub/echo",
            messages=(
                LMMessage(
                    role="user",
                    parts=(
                        LMTextPart(text="cache-mm-check"),
                        LMImagePart(data=_PNG_B64, media_type="image/png"),
                    ),
                ),
            ),
        )
        tool_req = LMRequest(
            model="stub/echo",
            messages=(
                LMMessage(role="user", parts=(LMTextPart(text="cache-tool-check"),)),
            ),
            tools=(LMFunctionTool(name="cached_tool"),),
        )
        reason_req = LMRequest(
            model="stub/echo",
            messages=(
                LMMessage(role="user", parts=(LMTextPart(text="cache-reason-check"),)),
            ),
            config=LMConfig(reasoning=LMReasoning(effort="low")),
        )

        warm_provider = StubProvider(supports_reasoning=True)
        warm_lm = DSPyTypedLMAdapter(
            warm_provider,
            cache=True,
            enable_multimodal=True,
            enable_tools=True,
            enable_reasoning=True,
        )
        assert warm_lm(img_req).text.startswith("stub: cache-mm-check")
        assert warm_lm(tool_req).text == "stub: cache-tool-check"
        assert warm_lm(reason_req).text == "stub: cache-reason-check"
        # Allowed repeat call still hits memory cache without another dispatch.
        assert warm_lm(tool_req).text == "stub: cache-tool-check"
        assert warm_provider.attempt_total == 3

        # Disabled capabilities must reject pre-effect instead of returning cached hits.
        strict_provider = StubProvider()
        strict_lm = DSPyTypedLMAdapter(
            strict_provider,
            cache=True,
            enable_multimodal=False,
            enable_tools=False,
            enable_reasoning=False,
        )
        with pytest.raises(_UNSUPPORTED_ERRORS) as mm_exc:
            strict_lm(img_req)
        assert "message_part:image" in _error_features(mm_exc.value)

        with pytest.raises(_UNSUPPORTED_ERRORS) as tool_exc:
            strict_lm(tool_req)
        assert "tools" in _error_features(tool_exc.value)

        with pytest.raises(_UNSUPPORTED_ERRORS) as reason_exc:
            strict_lm(reason_req)
        assert "reasoning" in _error_features(reason_exc.value)
        assert strict_provider.attempt_total == 0
    finally:
        dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)


def test_cached_adapter_enforces_indeterminate_latch_before_cache_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=True)
    try:
        cached_req = LMRequest(
            model="stub/echo",
            messages=(
                LMMessage(role="user", parts=(LMTextPart(text="cache-latch-check"),)),
            ),
        )
        poison_req = LMRequest(
            model="stub/echo",
            messages=(
                LMMessage(role="user", parts=(LMTextPart(text="cache-latch-trigger"),)),
            ),
        )
        provider = StubProvider()
        lm = DSPyTypedLMAdapter(provider, cache=True)
        assert lm(cached_req).text == "stub: cache-latch-check"
        assert provider.attempt_total == 1

        def _boom(*args: object, **kwargs: object) -> object:
            del args, kwargs
            raise RuntimeError("post-effect response processing failed")

        monkeypatch.setattr("dspx.image_effects.typed_provider_response", _boom)
        with pytest.raises(dspy.LMTransportError):
            lm(poison_req)

        # Even though cached_req is warm in memory cache, the latched adapter refuses it.
        with pytest.raises(dspy.LMTransportError) as latched_exc:
            lm(cached_req)
        cause = getattr(latched_exc.value, "__cause__", None)
        assert getattr(cause, "code", None) == "effect_indeterminate"
    finally:
        dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
