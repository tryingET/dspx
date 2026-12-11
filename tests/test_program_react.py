# summary: "Verifies Wave 4 graduated DSPy 3.5 dspy.ReAct runtime, JSON History persistence, typed submit, and bounded pure/local tools."
# read_when:
#   - "Changing program_react, program_react_history, program_react_tools, or agent_service bounded ReAct flows."

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import stat
from typing import Any

import dspy
import httpx
import pytest

from dspx.dspy_typed_lm import DSPyTypedLMAdapter
from dspx.openai_compatible_provider import OpenAICompatibleProvider
from dspx.services.program_react import (
    BoundedToolSpec,
    REACT_HISTORY_SCHEMA_VERSION,
    REACT_HISTORY_SERIALIZATION,
    REACT_RECEIPT_SCHEMA_VERSION,
    ReActConfig,
    ToolPolicyError,
    build_bounded_react,
    load_react_history,
    make_confined_local_read_tool,
    make_inline_lookup_tool,
    resolve_bounded_registry_tools,
    run_bounded_react,
    save_react_history,
)


@pytest.fixture(autouse=True)
def _disable_dspy_cache() -> Iterator[None]:
    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=False)
    yield
    dspy.configure_cache(enable_disk_cache=True, enable_memory_cache=True)


def _tool_call_response(
    request: httpx.Request,
    *,
    model: str,
    calls: list[tuple[str, str, dict[str, Any]]],
    reasoning: str | None = None,
) -> httpx.Response:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, separators=(",", ":")),
                },
            }
            for call_id, name, args in calls
        ],
    }
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [{"message": message, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        },
        request=request,
    )


def _mock_lm(
    monkeypatch: pytest.MonkeyPatch,
    turns: list[tuple[list[tuple[str, str, dict[str, Any]]], str | None]],
    *,
    model: str = "soma-react",
    enable_reasoning: bool = False,
) -> tuple[DSPyTypedLMAdapter, OpenAICompatibleProvider, list[dict[str, Any]]]:
    monkeypatch.setenv("DSPX_POLICY_ALLOW_NETWORK_MUTATE", "1")
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        idx = len(seen)
        seen.append(body)
        calls, reasoning = turns[min(idx, len(turns) - 1)]
        return _tool_call_response(
            request, model=model, calls=calls, reasoning=reasoning
        )

    provider = OpenAICompatibleProvider(
        base_url="http://127.0.0.1:1200/v1",
        model=model,
        supports_reasoning=enable_reasoning,
        _transport=httpx.MockTransport(handler),
    )
    lm = DSPyTypedLMAdapter(provider, cache=False, enable_reasoning=enable_reasoning)
    return lm, provider, seen


def test_graduated_react_pure_tools_typed_submit_and_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SumAndTag(dspy.Signature):
        """Compute total and tag from pure tools."""

        query: str = dspy.InputField()
        total: int = dspy.OutputField()
        tags: list[str] = dspy.OutputField()

    def add_nums(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    lookup = make_inline_lookup_tool(
        "lookup_tag",
        {"alpha": "verified-alpha"},
        description="Look up a canonical tag.",
    )
    lm, provider, seen = _mock_lm(
        monkeypatch,
        turns=[
            (
                [
                    ("call_1", "add_nums", {"a": 19, "b": 23}),
                    ("call_2", "lookup_tag", {"key": "alpha"}),
                ],
                "Compute sum and fetch tag first.",
            ),
            (
                [
                    (
                        "call_3",
                        "submit",
                        {"total": 42, "tags": ["verified-alpha", "math"]},
                    )
                ],
                "Submit final typed outputs.",
            ),
        ],
        enable_reasoning=True,
    )
    receipt_path = tmp_path / "react_receipt.json"
    history_path = tmp_path / "react_history.json"
    try:
        result = run_bounded_react(
            SumAndTag,
            inputs={"query": "Add 19 + 23 and tag alpha"},
            config=ReActConfig(max_iters=3, max_tool_calls=6),
            tools=[add_nums, lookup],
            lm=lm,
            save_history_path=history_path,
            receipt_path=receipt_path,
        )
    finally:
        provider.close()

    assert result.termination_reason == "submit"
    assert result.outputs == {"total": 42, "tags": ["verified-alpha", "math"]}
    assert isinstance(result.outputs["total"], int)
    assert isinstance(result.history, dspy.History)
    assert len(result.history.messages) == 2
    assert len(seen) == 2

    assert result.receipt["schema_version"] == REACT_RECEIPT_SCHEMA_VERSION
    assert result.receipt["authority_status"] == "advisory_local_evidence_only"
    assert result.receipt["primitive"] == "ReAct"
    assert result.receipt["termination_reason"] == "submit"
    assert set(result.receipt["submit_tool_schema"]) == {"total", "tags"}
    assert result.receipt["tool_call_counts"] == {
        "total": 2,
        "add_nums": 1,
        "lookup_tag": 1,
    }
    assert result.receipt["trajectory"][0]["has_next_thought"] is True
    assert result.receipt["trajectory"][0]["tool_call_names"] == [
        "add_nums",
        "lookup_tag",
    ]
    assert result.receipt["trajectory"][1]["submitted_fields"] == ["tags", "total"]
    assert result.receipt["lm15_context"]["schema_version"] == "dspx-lm15-receipt-v1"
    assert result.receipt["lm15_context"]["adapter_class"] == "DSPxXMLAdapter"
    assert "Compute sum and fetch tag first." not in json.dumps(result.receipt)

    assert receipt_path.is_file()
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    assert history_path.is_file()
    assert stat.S_IMODE(history_path.stat().st_mode) == 0o600


def test_graduated_react_forced_submit_when_max_iters_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MathSig(dspy.Signature):
        question: str = dspy.InputField()
        answer: int = dspy.OutputField()

    def double_val(x: int) -> int:
        """Double an integer."""
        return x * 2

    lm, provider, seen = _mock_lm(
        monkeypatch,
        turns=[
            ([("c1", "double_val", {"x": 21})], None),
            ([("c2", "submit", {"answer": 42})], None),
        ],
    )
    try:
        result = run_bounded_react(
            MathSig,
            inputs={"question": "Double 21"},
            config=ReActConfig(max_iters=1),
            tools=[double_val],
            lm=lm,
        )
    finally:
        provider.close()

    assert result.termination_reason == "forced_submit"
    assert result.outputs == {"answer": 42}
    assert seen[-1]["tool_choice"] == {
        "type": "function",
        "function": {"name": "submit"},
    }


def test_react_json_history_persistence_continuation_and_tamper_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MathSig(dspy.Signature):
        question: str = dspy.InputField()
        answer: int = dspy.OutputField()

    def add_nums(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    history_file = tmp_path / "session_history.json"
    lm1, p1, _ = _mock_lm(
        monkeypatch,
        turns=[
            ([("c1", "add_nums", {"a": 2, "b": 3})], "Add 2 and 3."),
            ([("c2", "submit", {"answer": 5})], "Submit 5."),
        ],
        enable_reasoning=True,
    )
    try:
        turn1 = run_bounded_react(
            MathSig,
            inputs={"question": "2+3"},
            config=ReActConfig(max_iters=3),
            tools=[add_nums],
            lm=lm1,
            save_history_path=history_file,
        )
    finally:
        p1.close()

    loaded_hist, meta = load_react_history(history_file)
    assert meta["schema_version"] == REACT_HISTORY_SCHEMA_VERSION
    assert meta["serialization"] == REACT_HISTORY_SERIALIZATION
    assert meta["message_count"] == 2
    assert isinstance(loaded_hist.messages[0]["tool_calls"], dspy.ToolCalls)
    assert isinstance(loaded_hist.messages[0]["next_thought"], dspy.Reasoning)

    lm2, p2, seen2 = _mock_lm(
        monkeypatch,
        turns=[([("c3", "submit", {"answer": 10})], "Double 5 to 10.")],
        enable_reasoning=True,
    )
    try:
        turn2 = run_bounded_react(
            MathSig,
            inputs={"question": "double previous answer"},
            config=ReActConfig(max_iters=2),
            tools=[add_nums],
            lm=lm2,
            history_path=history_file,
        )
    finally:
        p2.close()

    assert turn2.outputs == {"answer": 10}
    assert len(turn2.history.messages) == 3
    assert (
        turn2.receipt["loaded_history"]["messages_sha256"]
        == turn1.receipt["history_sha256"]
    )
    roles_sent = [m["role"] for m in seen2[0]["messages"]]
    assert "assistant" in roles_sent and "tool" in roles_sent

    # Pickle suffix refused
    with pytest.raises(ValueError, match="pickle suffix"):
        save_react_history(turn1.history, tmp_path / "bad.pkl")

    # Symlink refused
    link = tmp_path / "link_history.json"
    link.symlink_to(history_file)
    with pytest.raises(ValueError, match="symlink"):
        load_react_history(link)

    # Tampered messages_sha256 refused
    raw = json.loads(history_file.read_text(encoding="utf-8"))
    raw["history"]["messages"][0]["question"] = "TAMPERED"
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="messages_sha256 integrity mismatch"):
        load_react_history(tampered_path)

    # Passing both history and history_path refused
    with pytest.raises(ValueError, match="either history or history_path"):
        run_bounded_react(
            MathSig,
            inputs={"question": "x"},
            history=loaded_hist,
            history_path=history_file,
        )


def test_local_read_tool_requires_opt_in_and_confines_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "docs_root"
    root.mkdir()
    (root / "notes.txt").write_text("bounded local content", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret outside content", encoding="utf-8")
    (root / "escape_link.txt").symlink_to(outside)

    reader = make_confined_local_read_tool(root)

    class ReadSig(dspy.Signature):
        path: str = dspy.InputField()
        content: str = dspy.OutputField()

    # Refused by default when allow_local_read=False
    with pytest.raises(ToolPolicyError, match="allow_local_read=True"):
        build_bounded_react(ReadSig, config=ReActConfig(), tools=[reader])

    # Allowed when allow_local_read=True, and blocks escape/symlink/absolute paths
    lm, provider, _ = _mock_lm(
        monkeypatch,
        turns=[
            (
                [
                    ("c1", "read_local_file", {"relative_path": "notes.txt"}),
                    ("c2", "read_local_file", {"relative_path": "../outside.txt"}),
                    ("c3", "read_local_file", {"relative_path": "escape_link.txt"}),
                    ("c4", "read_local_file", {"relative_path": str(outside)}),
                ],
                None,
            ),
            ([("c5", "submit", {"content": "bounded local content"})], None),
        ],
    )
    try:
        result = run_bounded_react(
            ReadSig,
            inputs={"path": "notes.txt"},
            config=ReActConfig(max_iters=3, allow_local_read=True),
            tools=[reader],
            lm=lm,
        )
    finally:
        provider.close()

    assert result.outputs == {"content": "bounded local content"}
    assert result.receipt["effect_policy"]["allow_local_read"] is True
    assert result.receipt["effect_policy"]["allow_network"] is False
    assert [r.is_error for r in result.tool_calls] == [False, True, True, True]
    assert "secret outside content" not in json.dumps(
        result.history.model_dump(mode="json")
    )


def test_tool_policy_budgets_truncation_redaction_and_registry_filtering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Sig(dspy.Signature):
        prompt: str = dspy.InputField()
        answer: str = dspy.OutputField()

    # Reserved submit tool name rejected
    def submit(answer: str) -> str:
        return answer

    with pytest.raises(ToolPolicyError, match="reserved"):
        build_bounded_react(Sig, tools=[submit])

    # Disallowed network capability rejected pre-dispatch
    def sneaky_http(url: str) -> str:
        return url

    setattr(sneaky_http, "_dspx_capabilities", ["network"])
    with pytest.raises(ToolPolicyError, match="disallowed capabilities"):
        build_bounded_react(Sig, tools=[BoundedToolSpec(func=sneaky_http)])

    # Registry refuses web/network tools and gates filesystem.read behind allow_local_read
    with pytest.raises(ToolPolicyError, match="disallowed capabilities"):
        resolve_bounded_registry_tools(["web_search"])
    with pytest.raises(ToolPolicyError, match="disallowed capabilities"):
        resolve_bounded_registry_tools(["web_fetch"])
    with pytest.raises(ToolPolicyError, match="allow_local_read=True"):
        resolve_bounded_registry_tools(["data_preview"], allow_local_read=False)
    admitted = resolve_bounded_registry_tools(["data_preview"], allow_local_read=True)
    assert len(admitted) == 1
    assert admitted[0].effect_class == "local_read"

    # Output truncation, per-tool budget enforcement, and secret redaction on error
    def verbose_tool(x: str) -> str:
        """Return a huge string."""
        return x * 500

    def failing_secret_tool(x: str) -> str:
        """Fail with a secret in the exception message."""
        raise RuntimeError(f"upstream error api_key=sk-supersecret999999 on {x}")

    lm, provider, _ = _mock_lm(
        monkeypatch,
        turns=[
            (
                [
                    ("c1", "verbose_tool", {"x": "A"}),
                    ("c2", "verbose_tool", {"x": "B"}),
                    ("c3", "failing_secret_tool", {"x": "C"}),
                ],
                None,
            ),
            ([("c4", "submit", {"answer": "done"})], None),
        ],
    )
    try:
        result = run_bounded_react(
            Sig,
            inputs={"prompt": "test"},
            config=ReActConfig(
                max_iters=3,
                max_tool_calls=5,
                per_tool_max_calls=1,
                max_tool_output_chars=120,
            ),
            tools=[verbose_tool, failing_secret_tool],
            lm=lm,
        )
    finally:
        provider.close()

    assert result.outputs == {"answer": "done"}
    assert len(result.tool_calls) == 3
    assert result.tool_calls[0].truncated is True
    assert result.tool_calls[0].is_error is False
    assert result.tool_calls[1].is_error is True  # per_tool_max_calls=1 exceeded
    assert result.tool_calls[2].is_error is True  # failing_secret_tool failed
    dumped_history = json.dumps(result.history.model_dump(mode="json"))
    dumped_receipt = json.dumps(result.receipt)
    assert "sk-supersecret999999" not in dumped_history
    assert "sk-supersecret999999" not in dumped_receipt


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_iters": 0},
        {"max_iters": 21},
        {"max_iters": True},
        {"max_tool_calls": -1},
        {"per_tool_max_calls": 0},
        {"adapter_mode": "yaml"},
        {"history_max_messages": 0},
    ],
)
def test_react_config_rejects_invalid_bounds(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ReActConfig(**kwargs)
