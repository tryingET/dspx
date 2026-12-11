# summary: "Offline unit, integration, and security tests for bounded DSPy 3.5 dspy.RLM with History and image cropping."
# read_when:
#   - "Changing program_rlm, RLMConfig, zero-ambient sandbox factory, image cropping, or JSON History custody."

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import dspy
from dspy.primitives.code_interpreter import FinalOutput
from dspy.primitives.local_interpreter import LocalInterpreter
from PIL import Image as PILImage
import pytest

from dspx.image_admission import ImageContractError
from dspx.services.program_rlm import (
    RLMConfig,
    RLM_HISTORY_SCHEMA_VERSION,
    RLM_RECEIPT_SCHEMA_VERSION,
    admit_rlm_image,
    build_bounded_rlm,
    build_zero_ambient_python_interpreter_factory,
    crop_admitted_image,
    load_rlm_history,
    run_bounded_rlm,
    save_rlm_history,
)


class _ScriptedRLMEngine:
    """Deterministic DSPy 3.5 lm15 Engine emitting scripted Chat or XML responses."""

    def __init__(self, responses: list[tuple[str, str]]) -> None:
        self._responses = list(responses)
        self.calls: list[Any] = []

    def complete(self, request: Any) -> Any:
        from dspy.lm15 import Message, Response, TextPart, Usage

        self.calls.append(request)
        reasoning, code = (
            self._responses.pop(0)
            if self._responses
            else ("done", "SUBMIT(answer='fallback')")
        )
        prompt_text = " ".join(
            getattr(part, "text", "")
            for msg in getattr(request, "messages", ())
            for part in getattr(msg, "parts", ())
        )
        if "<plan>" in prompt_text or "<code" in prompt_text or "XML" in prompt_text:
            text = f"<plan>\n{reasoning}\n</plan>\n<code>\n{code}\n</code>"
        else:
            text = (
                f"[[ ## plan ## ]]\n{reasoning}\n"
                f"[[ ## code ## ]]\n{code}\n[[ ## completed ## ]]"
            )
        return Response(
            id=f"rlm-stub-{len(self.calls)}",
            model=str(getattr(request, "model", "stub/rlm-scripted")),
            message=Message.assistant((TextPart(text=text),)),
            finish_reason="stop",
            usage=Usage(input_tokens=1, output_tokens=1, total_tokens=2),
        )


def _make_scripted_lm(responses: list[tuple[str, str]]) -> dspy.BaseLM:
    return dspy.BaseLM(
        model="stub/rlm-scripted",
        cache=False,
        engine=_ScriptedRLMEngine(responses),
    )


class _DeterministicMockInterpreter:
    """In-memory deterministic CodeInterpreter implementing DSPy's CodeInterpreter protocol."""

    def __init__(
        self, *, invoke_crop: bool = False, invoke_tool_times: int = 0
    ) -> None:
        self.tools: dict[str, Any] = {}
        self.started = False
        self.shutdown_called = False
        self.executed_codes: list[str] = []
        self.seen_variables: list[dict[str, Any]] = []
        self._invoke_crop = invoke_crop
        self._invoke_tool_times = invoke_tool_times

    def start(self) -> None:
        self.started = True

    def execute(self, code: str, variables: dict[str, Any] | None = None) -> Any:
        self.executed_codes.append(code)
        if variables:
            self.seen_variables.append(dict(variables))
        if "SUBMIT" not in code:
            return "step-output"
        if self._invoke_crop and "crop_image" in self.tools:
            cropped = self.tools["crop_image"](
                image_index=0, left=0, top=0, right=4, bottom=4
            )
            return FinalOutput({"answer": f"cropped:{type(cropped).__name__}"})
        if self._invoke_tool_times and "echo_tool" in self.tools:
            for idx in range(self._invoke_tool_times):
                self.tools["echo_tool"](text=f"call-{idx}")
        return FinalOutput({"answer": "verified-42"})

    def shutdown(self) -> None:
        self.shutdown_called = True


def test_rlm_config_bounds_and_zero_ambient_python_interpreter() -> None:
    cfg = RLMConfig(
        max_iters=8,
        max_llm_calls=12,
        max_output_chars=4096,
        allow_image_cropping=True,
        history_max_messages=10,
        max_tool_calls=16,
    )
    assert cfg.to_dict()["allow_image_cropping"] is True

    default_factory = build_zero_ambient_python_interpreter_factory(
        allow_image_cropping=False
    )
    interp = default_factory()
    assert interp.enable_read_paths == []
    assert interp.enable_write_paths == []
    assert interp.enable_env_vars == []
    assert interp.enable_network_access == []
    assert interp.sync_files is False
    assert interp.sandbox_packages == ()

    img_factory = build_zero_ambient_python_interpreter_factory(
        allow_image_cropping=True
    )
    img_interp = img_factory()
    assert img_interp.sandbox_packages == ("pillow",)

    for bad in (
        {"max_iters": 0},
        {"max_iters": 33},
        {"max_llm_calls": 101},
        {"max_output_chars": 100},
        {"history_max_messages": 0},
        {"max_tool_calls": 0},
        {"allow_image_cropping": "yes"},
    ):
        with pytest.raises(ValueError):
            RLMConfig(**bad)  # type: ignore[arg-type]


def test_rlm_blocks_unsandboxed_local_interpreter_by_default() -> None:
    with pytest.raises(ValueError, match="not a security sandbox"):
        build_bounded_rlm(
            "context -> answer",
            config=RLMConfig(),
            interpreter_factory=LocalInterpreter,
        )

    # Also catches a factory closure returning LocalInterpreter at runtime.
    rlm, _ = build_bounded_rlm(
        "context -> answer",
        config=RLMConfig(),
        interpreter_factory=lambda: LocalInterpreter(),
    )
    with pytest.raises(ValueError, match="not a security sandbox"):
        rlm._interpreter_factory()

    # Explicit opt-in stamps unsandboxed posture cleanly.
    _, posture = build_bounded_rlm(
        "context -> answer",
        config=RLMConfig(allow_unsandboxed_local_interpreter=True),
        interpreter_factory=LocalInterpreter,
    )
    assert posture == "unsandboxed_local_subprocess_opt_in"


def test_rlm_image_admission_privacy_and_deterministic_cropping() -> None:
    pil = PILImage.new("RGB", (16, 12), color=(10, 20, 30))
    admitted, commitment = admit_rlm_image(pil)
    assert isinstance(admitted, dspy.Image)
    assert admitted.url.startswith("data:image/png;base64,")
    assert commitment.width == 16 and commitment.height == 12
    assert len(commitment.sha256) == 64

    cropped, crop_commitment = crop_admitted_image(
        admitted, left=2, top=2, right=10, bottom=8
    )
    assert isinstance(cropped, dspy.Image)
    assert crop_commitment.width == 8 and crop_commitment.height == 6
    assert crop_commitment.crop_box == (2, 2, 10, 8)
    assert crop_commitment.source_sha256 == commitment.sha256

    # Reject host filesystem paths (even via model_construct) and remote HTTP URLs!
    with pytest.raises(ImageContractError, match="image_privacy"):
        admit_rlm_image(dspy.Image.model_construct(url="/etc/passwd"))
    with pytest.raises(ImageContractError, match="image_privacy"):
        admit_rlm_image(dspy.Image(url="https://example.com/secret.png"))

    # Reject out-of-bounds or non-integer crop coordinates.
    with pytest.raises(ValueError, match="out of bounds"):
        crop_admitted_image(admitted, left=0, top=0, right=20, bottom=10)
    with pytest.raises(ValueError, match="must be an integer"):
        crop_admitted_image(admitted, left=0.5, top=0, right=4, bottom=4)  # type: ignore[arg-type]


def test_rlm_multi_turn_history_save_load_image_crop_and_receipt(
    tmp_path: Path,
) -> None:
    action_reply = ("Inspect input and submit.", "SUBMIT(answer='verified-42')")
    history_path = tmp_path / "rlm_history.json"
    receipt_path = tmp_path / "rlm_receipt.json"

    lm_turn1 = _make_scripted_lm([action_reply])
    interp_1 = _DeterministicMockInterpreter(invoke_crop=True)
    pil = PILImage.new("RGB", (12, 12), color=(40, 80, 120))

    res1 = run_bounded_rlm(
        "image, question -> answer",
        inputs={"image": pil, "question": "Crop top-left 4x4"},
        config=RLMConfig(
            max_iters=3,
            max_llm_calls=4,
            allow_image_cropping=True,
            history_max_messages=4,
        ),
        lm=lm_turn1,
        save_history_path=history_path,
        receipt_path=receipt_path,
        interpreter_factory=lambda: interp_1,
    )

    assert res1.outputs["answer"] == "cropped:Image"
    assert interp_1.shutdown_called is True
    assert history_path.is_file()
    assert (history_path.stat().st_mode & 0o777) == 0o600
    assert (receipt_path.stat().st_mode & 0o777) == 0o600

    saved_envelope = json.loads(history_path.read_text(encoding="utf-8"))
    assert saved_envelope["schema_version"] == RLM_HISTORY_SCHEMA_VERSION
    assert saved_envelope["serialization"] == "json_only_no_pickle"
    assert saved_envelope["restores_interpreter_variables"] is False

    assert res1.receipt["schema_version"] == RLM_RECEIPT_SCHEMA_VERSION
    assert res1.receipt["authority_status"] == "advisory_local_evidence_only"
    assert res1.receipt["restores_interpreter_variables"] is False
    assert len(res1.receipt["image_commitments"]) == 1
    assert len(res1.receipt["cropped_image_commitments"]) == 1
    assert res1.receipt["cropped_image_commitments"][0]["crop_box"] == [0, 0, 4, 4]

    # Turn 2 loads verified pickle-free JSON history and appends cleanly.
    lm_turn2 = _make_scripted_lm([action_reply])
    interp_2 = _DeterministicMockInterpreter()
    res2 = run_bounded_rlm(
        "question -> answer",
        inputs={"question": "Follow-up turn"},
        config=RLMConfig(max_iters=3, history_max_messages=4),
        lm=lm_turn2,
        history_path=history_path,
        interpreter_factory=lambda: interp_2,
    )
    assert res2.outputs["answer"] == "verified-42"
    assert res2.receipt["loaded_history"]["message_count"] == 1
    assert res2.receipt["history_message_count"] == 2
    assert len(res2.history.messages) == 2

    # Turn 3 with history_max_messages=1 truncates the 2-message input history down to 1 before appending turn 3.
    lm_turn3 = _make_scripted_lm([action_reply])
    interp_3 = _DeterministicMockInterpreter()
    res3 = run_bounded_rlm(
        "question -> answer",
        inputs={"question": "Bounded history turn"},
        config=RLMConfig(max_iters=3, history_max_messages=1),
        lm=lm_turn3,
        history=res2.history,
        interpreter_factory=lambda: interp_3,
    )
    assert res3.outputs["answer"] == "verified-42"
    assert len(res3.history.messages) == 2


def test_rlm_tool_budget_and_history_fail_closed_security(tmp_path: Path) -> None:
    # Tool budget enforcement.
    action_reply = ("Call tool.", "SUBMIT(answer='ok')")

    def echo_tool(text: str) -> str:
        return text

    lm = _make_scripted_lm([action_reply])
    interp = _DeterministicMockInterpreter(invoke_tool_times=3)
    with pytest.raises(RuntimeError, match="tool call budget exceeded"):
        run_bounded_rlm(
            "question -> answer",
            inputs={"question": "run tool"},
            config=RLMConfig(max_iters=2, max_tool_calls=2),
            tools=[echo_tool],
            lm=lm,
            interpreter_factory=lambda: interp,
        )

    # History fail-closed security checks.
    hist_path = tmp_path / "hist.json"
    save_rlm_history(dspy.History(messages=[{"q": "hello", "a": "world"}]), hist_path)
    loaded, meta = load_rlm_history(hist_path)
    assert len(loaded.messages) == 1 and meta["restores_interpreter_variables"] is False

    # Reject pickle suffix.
    with pytest.raises(ValueError, match="pickle suffix"):
        save_rlm_history(loaded, tmp_path / "bad.pkl")

    # Reject tampered messages_sha256.
    tampered = json.loads(hist_path.read_text(encoding="utf-8"))
    tampered["history"]["messages"][0]["a"] = "hacked"
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity mismatch"):
        load_rlm_history(tampered_path)

    # Reject symlink history path.
    link_path = tmp_path / "hist_link.json"
    os.symlink(hist_path, link_path)
    with pytest.raises(ValueError, match="symlink"):
        load_rlm_history(link_path)
