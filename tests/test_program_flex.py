# summary: "Offline unit, security AST, persistence, and execution tests for opt-in sandboxed DSPy 3.5 dspy.Flex."
# read_when:
#   - "Changing program_flex, program_flex_state, AST safety rules, or dspx-gepa-flex-state-v1 persistence."

from __future__ import annotations

import json
from pathlib import Path

import dspy
from dspy.primitives.local_interpreter import LocalInterpreter
import pytest

from dspx.dspy_typed_lm import DSPyTypedLMAdapter
from dspx.services.optimize_gepa_state_schema import (
    GEPAStateError,
    extract_gepa_state,
)
from dspx.services.program_flex import (
    FLEX_RECEIPT_SCHEMA_VERSION,
    FLEX_SERIALIZATION_MODE,
    FLEX_STATE_FILENAME,
    FLEX_STATE_SCHEMA_VERSION,
    FlexConfig,
    FlexOptInRequiredError,
    FlexSourceSafetyError,
    apply_flex_state,
    bind_verified_flex_source,
    build_sandboxed_flex,
    extract_flex_state,
    load_flex_state,
    run_sandboxed_flex,
    save_flex_state,
    validate_flex_state,
    verify_flex_module_source,
)
from dspx.stub_provider import StubProvider

SAFE_FLEX_SRC = """\
import dspy


class SafeFlexModule(dspy.Module):
    def __init__(self):
        super().__init__()
        self.predict = dspy.Predict("question -> answer")

    def forward(self, question: str) -> dspy.Prediction:
        return self.predict(question=question)
"""


def test_flex_requires_explicit_opt_in_everywhere(tmp_path: Path) -> None:
    with pytest.raises(FlexOptInRequiredError):
        build_sandboxed_flex("question -> answer")
    with pytest.raises(FlexOptInRequiredError):
        build_sandboxed_flex("question -> answer", config=FlexConfig(allow_flex=False))

    flex, audit, posture = build_sandboxed_flex(
        "question -> answer",
        config=FlexConfig(allow_flex=True, max_predictor_calls=8),
    )
    assert audit.ast_verified is True
    assert posture == "pyodide_wasm_zero_ambient"

    with pytest.raises(FlexOptInRequiredError):
        bind_verified_flex_source(flex, SAFE_FLEX_SRC, allow_flex=False)
    with pytest.raises(FlexOptInRequiredError):
        run_sandboxed_flex(
            flex, inputs={"question": "hi"}, config=FlexConfig(allow_flex=False)
        )
    with pytest.raises(FlexOptInRequiredError):
        extract_flex_state(
            flex,
            allow_flex=False,
            input_keys=["question"],
            output_keys=["answer"],
            dspy_version="3.5.0",
            gepa_version="0.1.4",
        )
    with pytest.raises(FlexOptInRequiredError):
        save_flex_state(
            flex,
            out_dir=tmp_path / "flex_out",
            allow_flex=False,
            input_keys=["question"],
            output_keys=["answer"],
            dspy_version="3.5.0",
        )
    with pytest.raises(FlexOptInRequiredError):
        load_flex_state(tmp_path / "flex_out", allow_flex=False)
    with pytest.raises(FlexOptInRequiredError):
        validate_flex_state({}, allow_flex=False)
    with pytest.raises(FlexOptInRequiredError):
        apply_flex_state(flex, {}, allow_flex=False)


@pytest.mark.parametrize(
    "bad_src",
    [
        "",
        "x = 1",
        "class NoForward(dspy.Module):\n    pass\n",
        "import os\nclass M(dspy.Module):\n    def forward(self, q): return os.getcwd()\n",
        "import subprocess\nclass M(dspy.Module):\n    def forward(self, q): return subprocess\n",
        "import pathlib\nclass M(dspy.Module):\n    def forward(self, q): return pathlib\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return dspy.LM('m')\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return dspy.configure(lm=None)\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return dspy.Flex('a -> b')\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return open('/etc/passwd')\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return getattr(dspy, 'settings')\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return ().__class__.__subclasses__()\n",
        "import dspy\nclass M(dspy.Module):\n    def forward(self, q): return __import__('os')\n",
        "from dspy import LM\nclass M(dspy.Module):\n    def forward(self, q): return LM\n",
    ],
)
def test_flex_ast_verifier_rejects_unsafe_sources(bad_src: str) -> None:
    with pytest.raises(FlexSourceSafetyError):
        verify_flex_module_source(bad_src)


def test_flex_config_validation_and_bind_rejects_unsafe_source() -> None:
    for bad in (
        {"allow_flex": "yes"},
        {"allow_flex": True, "max_predictor_calls": 0},
        {"allow_flex": True, "max_predictor_calls": 201},
        {"allow_flex": True, "allow_image_cropping": 1},
    ):
        with pytest.raises(ValueError):
            FlexConfig(**bad)  # type: ignore[arg-type]

    flex, _, _ = build_sandboxed_flex(
        "question -> answer", config=FlexConfig(allow_flex=True)
    )
    original_src = flex.module_src
    with pytest.raises(FlexSourceSafetyError):
        bind_verified_flex_source(
            flex,
            "import os\nclass M(dspy.Module):\n    def forward(self, question): return os.getcwd()\n",
            allow_flex=True,
        )
    assert flex.module_src == original_src


def test_flex_blocks_local_interpreter_by_default_and_pure_gepa_state_still_rejects_flex() -> (
    None
):
    with pytest.raises(ValueError, match="not a security sandbox"):
        build_sandboxed_flex(
            "question -> answer",
            config=FlexConfig(allow_flex=True),
            interpreter_factory=LocalInterpreter,
        )

    flex, _, _ = build_sandboxed_flex(
        "question -> answer",
        config=FlexConfig(allow_flex=True),
        module_src=SAFE_FLEX_SRC,
    )
    # Pure-data dspx-gepa-state-v1 MUST continue rejecting dspy.Flex!
    with pytest.raises(GEPAStateError, match="Flex"):
        extract_gepa_state(
            flex,
            input_keys=["question"],
            output_keys=["answer"],
            dspy_version="3.5.0",
            gepa_version="0.1.4",
        )


def test_flex_state_v1_roundtrip_and_tamper_resistance(tmp_path: Path) -> None:
    class CompositeProgram(dspy.Module):
        def __init__(self) -> None:
            super().__init__()
            self.header = dspy.Predict("question -> answer")
            self.flex = build_sandboxed_flex(
                "question -> answer",
                config=FlexConfig(allow_flex=True, max_predictor_calls=12),
                module_src=SAFE_FLEX_SRC,
            )[0]

        def forward(self, question: str) -> dspy.Prediction:
            return self.flex(question=question)

    prog = CompositeProgram()
    header_sig = prog.header.signature
    assert header_sig is not None
    prog.header.signature = header_sig.with_instructions("Verified header instruction.")
    out_dir = tmp_path / "flex_state"
    manifest = save_flex_state(
        prog,
        out_dir=out_dir,
        allow_flex=True,
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )
    assert manifest["contains_sandboxed_module_src"] is True
    assert manifest["allow_flex_opt_in_required"] is True
    assert manifest["authority_status"] == "advisory_local_evidence_only"
    assert manifest["state_schema_version"] == FLEX_STATE_SCHEMA_VERSION
    assert manifest["serialization"] == FLEX_SERIALIZATION_MODE
    assert not list(out_dir.rglob("*.pkl"))

    loaded_state = load_flex_state(out_dir, allow_flex=True)
    assert loaded_state["contains_sandboxed_module_src"] is True

    fresh = CompositeProgram()
    fresh_sig = fresh.header.signature
    assert fresh_sig is not None
    fresh.header.signature = fresh_sig.with_instructions("stale")
    apply_flex_state(fresh, loaded_state, allow_flex=True)
    updated_sig = fresh.header.signature
    assert updated_sig is not None
    assert updated_sig.instructions == "Verified header instruction."
    assert fresh.flex.module_src == SAFE_FLEX_SRC

    # Tampered module_src inside saved JSON MUST fail closed!
    state_file = out_dir / FLEX_STATE_FILENAME
    tampered = json.loads(state_file.read_text(encoding="utf-8"))
    tampered["flex_modules"][0]["module_src"] = SAFE_FLEX_SRC + "\n# tampered\n"
    state_file.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises((ValueError, FlexSourceSafetyError)):
        load_flex_state(out_dir, allow_flex=True)

    # Even skipping manifest check, source_sha256 mismatch MUST fail closed!
    with pytest.raises(FlexSourceSafetyError, match="source_sha256"):
        load_flex_state(out_dir, allow_flex=True, verify_manifest=False)


def test_flex_end_to_end_forward_and_receipt_custody(tmp_path: Path) -> None:
    cfg = FlexConfig(
        allow_flex=True,
        max_predictor_calls=8,
        allow_unsandboxed_local_interpreter=True,
    )
    flex, audit, posture = build_sandboxed_flex(
        "question -> answer",
        config=cfg,
        module_src=SAFE_FLEX_SRC,
        interpreter_factory=LocalInterpreter,
    )
    assert audit.module_class_name == "SafeFlexModule"
    assert posture == "unsandboxed_local_subprocess_opt_in"

    receipt_path = tmp_path / "flex_receipt.json"
    lm = DSPyTypedLMAdapter(StubProvider())
    res = run_sandboxed_flex(
        flex,
        inputs={"question": "What is 2+2?"},
        config=cfg,
        lm=lm,
        sandbox_posture=posture,
        receipt_path=receipt_path,
    )

    assert "answer" in res.outputs
    assert res.receipt["schema_version"] == FLEX_RECEIPT_SCHEMA_VERSION
    assert res.receipt["authority_status"] == "advisory_local_evidence_only"
    assert res.receipt["allow_flex_opted_in"] is True
    assert res.receipt["contains_sandboxed_module_src"] is True
    assert res.receipt["zero_ambient_effects"] is False
    assert receipt_path.is_file()
    assert (receipt_path.stat().st_mode & 0o777) == 0o600
