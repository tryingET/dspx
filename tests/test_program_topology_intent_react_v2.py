# summary: "Tests that retired ReActV2 and ProgramOfThought primitives fail closed while graduated ReAct keeps declared tool refs unbound."
# read_when:
#   - "Changing retired primitive checks, ReAct tool_refs, or topology materialization."

from __future__ import annotations

import pytest

from dspx.services.program_intent import ProgramIntent


@pytest.mark.parametrize(
    ("primitive", "match"),
    [
        ("ReActV2", "graduated into dspy.ReAct"),
        ("react_v2", "graduated into dspy.ReAct"),
        ("react-v2", "graduated into dspy.ReAct"),
        ("ProgramOfThought", "removed in DSPy 3.5"),
        ("program_of_thought", "removed in DSPy 3.5"),
    ],
)
def test_retired_primitives_rejected_even_with_legacy_opt_in(
    monkeypatch: pytest.MonkeyPatch,
    primitive: str,
    match: str,
) -> None:
    monkeypatch.setenv("DSPX_PROGRAM_GEN_ENABLE_REACT_V2", "1")
    with pytest.raises(ValueError, match=match):
        ProgramIntent(
            name="RetiredPrimitivePipelineProgram",
            objective="Attempt to declare a retired DSPy primitive.",
            inputs=["question"],
            outputs=["answer"],
            options={"enable_react_v2_materialization": True},
            topology={
                "kind": "pipeline",
                "execution_status": "declared_not_materialized",
                "modules": [
                    {
                        "id": "reason_answer",
                        "primitive": primitive,
                        "signature": {
                            "name": "ReasonAnswer",
                            "inputs": ["question"],
                            "outputs": ["answer"],
                        },
                        "tools": [],
                        "max_iters": 2,
                    }
                ],
                "edges": [
                    {"from": "input", "to": "reason_answer"},
                    {"from": "reason_answer", "to": "output"},
                ],
            },
        )


def test_graduated_react_tool_refs_remain_declared_and_unbound() -> None:
    intent = ProgramIntent(
        name="ReActToolRefProgram",
        objective="Declare graduated ReAct reasoning with a descriptor-only tool ref.",
        inputs=["question"],
        outputs=["answer"],
        topology={
            "kind": "pipeline",
            "execution_status": "declared_not_materialized",
            "modules": [
                {
                    "id": "reason_answer",
                    "primitive": "ReAct",
                    "signature": {
                        "name": "ReasonAnswer",
                        "inputs": ["question"],
                        "outputs": ["answer"],
                    },
                    "tools": [],
                    "tool_refs": ["lookup_policy"],
                    "max_iters": 2,
                }
            ],
            "edges": [
                {"from": "input", "to": "reason_answer"},
                {"from": "reason_answer", "to": "output"},
            ],
        },
        capabilities={
            "declarations": [
                {"id": "lookup_policy", "kind": "tool", "effect_class": "pure"}
            ]
        },
    )

    module = intent.topology["modules"][0]
    assert module["primitive"] == "ReAct"
    assert module["react"]["tools"] == []
    assert module["react"]["declared_tool_refs"] == ["lookup_policy"]
    assert module["react"]["tool_binding_status"] == "declared_refs_only_not_bound"
