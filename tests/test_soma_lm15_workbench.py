# summary: "Verifies DSPy 3.5 native lm15 Engine + Soma loopback workbench without litellm or dspy-ai."

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, distribution, version
import json

import dspy
import httpx
import pytest

from dspx.dspy_typed_lm import DSPxLM15Engine, DSPyTypedLMAdapter
from dspx.openai_compatible_provider import OpenAICompatibleProvider
from dspx.provider_contract import EffectDisposition
from dspx.provider_registry import (
    SOMA_DEFAULT_BASE_URL,
    SOMA_DEFAULT_MODEL,
    create_soma,
)


def test_dspy_35_runtime_has_no_litellm_or_dspy_ai() -> None:
    assert version("dspy") == "3.5.0"
    assert version("gepa") == "0.1.4"
    for removed in ("litellm", "dspy-ai"):
        with pytest.raises(PackageNotFoundError):
            distribution(removed)


def test_create_soma_uses_canonical_loopback_and_lm15_engine() -> None:
    lm = create_soma()
    assert isinstance(lm, DSPyTypedLMAdapter)
    assert isinstance(lm.engine, DSPxLM15Engine)
    assert lm.model == SOMA_DEFAULT_MODEL == "baseline-text"
    assert isinstance(lm.provider, OpenAICompatibleProvider)
    assert lm.provider.model == SOMA_DEFAULT_MODEL
    assert (
        lm.provider.base_endpoint
        == SOMA_DEFAULT_BASE_URL
        == "http://127.0.0.1:1200/v1"
    )


def test_soma_predict_end_to_end_via_lm15_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    seen_requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append(body)
        return httpx.Response(
            200,
            json={
                "id": "soma-1",
                "object": "chat.completion",
                "model": "baseline-text",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "[[ ## answer ## ]]\n42\n\n[[ ## completed ## ]]",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 6,
                    "total_tokens": 18,
                },
            },
        )

    provider = OpenAICompatibleProvider(
        base_url=SOMA_DEFAULT_BASE_URL,
        model=SOMA_DEFAULT_MODEL,
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False)
    try:
        with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
            pred = dspy.Predict("question -> answer")(question="What is 6 * 7?")
    finally:
        provider.close()

    assert pred.answer == "42"
    assert len(seen_requests) == 1
    assert seen_requests[0]["model"] == "baseline-text"
    assert provider.terminal_effect is EffectDisposition.COMPLETED_SUCCESS


def test_soma_refuses_dispatch_without_network_mutate_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", raising=False)
    dispatched = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal dispatched
        dispatched = True
        return httpx.Response(200, json={})

    provider = OpenAICompatibleProvider(
        base_url=SOMA_DEFAULT_BASE_URL,
        model=SOMA_DEFAULT_MODEL,
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False)
    try:
        with dspy.context(lm=lm, adapter=dspy.ChatAdapter()):
            with pytest.raises(dspy.LMTransportError) as exc_info:
                dspy.Predict("question -> answer")(question="ping")
    finally:
        provider.close()

    assert dispatched is False
    cause = exc_info.value.__cause__
    assert getattr(cause, "code", None) == EffectDisposition.PREFLIGHT_REJECTED.value
