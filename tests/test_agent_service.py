# summary: "Tests agent-service ReAct construction, invocation, and answer extraction."
# read_when:
#   - "You are changing the DSPx agent service signature, tool wiring, iteration controls, or return handling."

from __future__ import annotations

from typing import Any

from dspx.services import agent_service


def test_agent_service_react_uses_signature_type(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class FakeAgent:
        def __init__(
            self, signature: type, *, tools: list[Any], max_iters: int
        ) -> None:
            captured["signature"] = signature
            captured["tools"] = tools
            captured["max_iters"] = max_iters

        def __call__(self, *, question: str) -> object:
            captured["question"] = question

            class Prediction:
                answer = "stubbed answer"

            return Prediction()

    monkeypatch.setattr(agent_service, "load_config_env", lambda: None)
    monkeypatch.setattr(agent_service, "enable_mlflow_from_env", lambda: None)
    monkeypatch.setattr(agent_service, "create_from_env", lambda: object())
    monkeypatch.setattr(agent_service.dspy, "configure", lambda **_kwargs: None)
    monkeypatch.setattr(agent_service.dspy, "ReAct", FakeAgent)

    answer = agent_service.run("What changed?", max_iters=5)

    assert answer == "stubbed answer"
    assert captured["signature"] is agent_service.AgentQuestionAnswer
    assert captured["tools"] == []
    assert captured["max_iters"] == 5
    assert captured["question"] == "What changed?"


def test_agent_service_run_bounded_returns_react_result_and_receipt(
    tmp_path, monkeypatch
) -> None:
    import json
    import httpx
    from dspx.dspy_typed_lm import DSPyTypedLMAdapter
    from dspx.openai_compatible_provider import OpenAICompatibleProvider

    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    monkeypatch.setattr(agent_service, "load_config_env", lambda: None)
    monkeypatch.setattr(agent_service, "enable_mlflow_from_env", lambda: None)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "soma-agent",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_submit",
                                    "type": "function",
                                    "function": {
                                        "name": "submit",
                                        "arguments": json.dumps(
                                            {"answer": "graduated answer"}
                                        ),
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 4,
                    "total_tokens": 9,
                },
            },
            request=request,
        )

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model="soma-agent",
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False)
    monkeypatch.setattr(agent_service, "create_from_env", lambda: lm)

    receipt_path = tmp_path / "agent_receipt.json"
    history_path = tmp_path / "agent_history.json"
    try:
        result = agent_service.run_bounded(
            "What changed?",
            max_iters=3,
            save_history_path=history_path,
            receipt_path=receipt_path,
        )
    finally:
        provider.close()

    assert result.outputs == {"answer": "graduated answer"}
    assert result.termination_reason == "submit"
    assert receipt_path.is_file()
    assert history_path.is_file()
