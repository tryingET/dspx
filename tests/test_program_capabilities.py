# summary: "Tests program capability descriptors, declarations, and fail-closed primitive materialization policies."
# read_when:
#   - "Changing capability registries, retired primitive fail-closed checks, retrievers, or custom declarations."

from __future__ import annotations

import json

import pytest

from dspx.services.program_capabilities import (
    build_program_capability_registry,
    capability_contract_for_primitive,
    module_capability_ref,
)
from dspx.services.program_intent import ProgramIntent


def test_builtin_capability_registry_is_descriptor_only_and_fail_closed() -> None:
    intent = ProgramIntent(
        name="CapabilityProgram",
        objective="Answer from context.",
        inputs=["context"],
        outputs=["answer"],
    )

    registry = build_program_capability_registry(intent)

    assert registry["schema_version"] == "program-capability-registry-v1"
    assert registry["status"] == "descriptor_only_no_runtime_binding"
    assert registry["materialization_policy"] == {
        "default": "fail_closed",
        "materializable_primitives": ["ChainOfThought", "Predict"],
        "conditional_materializable_primitives": {
            "ReAct": "explicit bounded materializable topology module with tools=[] and bounded max_iters only",
            "Retriever": "explicit bounded materializable topology module with retriever.mode=inline_corpus or local_corpus_snapshot only; local snapshots are normalized into generated inline adapters during materialization",
        },
        "unsupported_primitives_are_declared_only": True,
        "custom_imports_are_declarations_only": True,
        "external_tools_retrievers_are_not_bound_or_executed": True,
        "react_materialization_requires_empty_tools": True,
    }
    by_id = {item["capability_id"]: item for item in registry["builtin_capabilities"]}
    assert by_id["dspy.primitive.Predict"]["materializable"] is True
    assert by_id["dspy.primitive.ChainOfThought"]["materializable"] is True
    assert by_id["dspy.primitive.Retriever"]["materializable"] is False
    assert by_id["dspy.primitive.Retriever"]["conditional_materializable"] is True
    assert by_id["dspy.primitive.ReAct"]["materializable"] is False
    assert by_id["dspy.primitive.ReAct"]["conditional_materializable"] is True
    assert "dspy.primitive.ReActV2" not in by_id
    assert "dspy.primitive.ProgramOfThought" not in by_id
    assert by_id["dspy.primitive.Custom"]["materializable"] is False
    assert registry["external_retriever_readiness"] == {
        "schema_version": "program-external-retriever-readiness-v1",
        "status": "not_requested",
        "retriever_declaration_count": 0,
        "retriever_declaration_ids": [],
        "safe_materializable_modes": ["inline_corpus", "local_corpus_snapshot"],
        "live_retrievers_enabled": False,
        "external_retriever_execution_allowed": False,
        "required_before_enablement": [],
        "effect": {
            "retriever_called": False,
            "network": False,
            "filesystem_read": False,
            "subprocess": False,
            "external_authority": False,
        },
    }
    assert registry["custom_module_readiness"] == {
        "schema_version": "program-custom-module-readiness-v1",
        "status": "not_requested",
        "custom_declaration_count": 0,
        "custom_declaration_ids": [],
        "imports_enabled": False,
        "custom_module_execution_allowed": False,
        "required_before_enablement": [],
        "effect": {
            "custom_import_loaded": False,
            "filesystem_read": False,
            "network": False,
            "subprocess": False,
            "external_authority": False,
        },
    }
    assert registry["effects"] == {
        "provider_called": False,
        "tool_called": False,
        "custom_import_loaded": False,
        "network": False,
        "filesystem_read": False,
        "filesystem_write": False,
        "subprocess": False,
        "external_authority": False,
    }
    assert registry["non_authority"]["promotion_authority"] is False
    assert registry["non_authority"]["external_mutation"] is False
    assert json.dumps(registry, sort_keys=True)


@pytest.mark.parametrize(
    ("primitive", "match"),
    [
        ("ReActV2", "graduated into dspy.ReAct"),
        ("react_v2", "graduated into dspy.ReAct"),
        ("ProgramOfThought", "removed in DSPy 3.5"),
        ("program_of_thought", "removed in DSPy 3.5"),
    ],
)
def test_retired_primitives_fail_closed_in_intent_and_capabilities(
    primitive: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        ProgramIntent(
            name="RetiredPrimitiveProgram",
            objective="Reject retired DSPy primitives.",
            inputs=["question"],
            outputs=["answer"],
            topology={
                "kind": "pipeline",
                "execution_status": "declared_not_materialized",
                "modules": [
                    {
                        "id": "agent",
                        "primitive": primitive,
                        "signature": {
                            "name": "RetiredAgent",
                            "inputs": ["question"],
                            "outputs": ["answer"],
                        },
                    }
                ],
                "edges": [
                    {"from": "input", "to": "agent"},
                    {"from": "agent", "to": "output"},
                ],
            },
        )
    with pytest.raises(ValueError, match=match):
        capability_contract_for_primitive(primitive)
    with pytest.raises(ValueError, match=match):
        module_capability_ref({"id": "agent", "primitive": primitive})
    with pytest.raises(ValueError, match=match):
        ProgramIntent(
            name="RetiredCapabilityProgram",
            objective="Reject retired primitive declarations.",
            inputs=["question"],
            outputs=["answer"],
            capabilities={
                "declarations": [
                    {"id": "agent", "kind": "dspy_primitive", "primitive": primitive}
                ]
            },
        )


def test_retriever_capability_declaration_preserves_bounded_inline_config() -> None:
    intent = ProgramIntent(
        name="BoundedRetrieverDeclarationProgram",
        objective="Retrieve bounded local policy docs.",
        inputs=["question"],
        outputs=["answer"],
        capabilities={
            "declarations": [
                {
                    "id": "policy_docs",
                    "kind": "retriever",
                    "retriever": {
                        "mode": "inline_corpus",
                        "k": 1,
                        "documents": [{"id": "p1", "text": "Policy document."}],
                    },
                }
            ]
        },
    )

    declaration = intent.capabilities["declarations"][0]
    assert declaration["retriever"] == {
        "mode": "inline_corpus",
        "k": 1,
        "documents": [{"id": "p1", "text": "Policy document."}],
    }
    registry = build_program_capability_registry(intent)
    assert registry["external_retriever_readiness"]["live_retrievers_enabled"] is False
    assert (
        registry["external_retriever_readiness"]["external_retriever_execution_allowed"]
        is False
    )


def test_capability_declarations_are_validated_but_not_bound() -> None:
    intent = ProgramIntent(
        name="RetrieverDeclaredProgram",
        objective="Answer with declared future retrieval.",
        inputs=["question"],
        outputs=["answer"],
        capabilities={
            "declarations": [
                {
                    "id": "local_docs",
                    "kind": "retriever",
                    "module": "dspx.local.docs",
                    "inputs": ["question"],
                    "outputs": ["passages"],
                },
                {
                    "id": "safe_helper",
                    "kind": "custom_import",
                    "import": "company.package.helper",
                },
            ]
        },
    )

    registry = build_program_capability_registry(intent)

    assert registry["declared_capabilities"][0]["id"] == "local_docs"
    assert registry["declared_capabilities"][0]["status"] == "declared_only_not_bound"
    assert registry["declared_capabilities"][0]["runtime_binding"] == "none"
    assert registry["declared_capabilities"][0]["effects"]["tool_called"] is False
    assert (
        registry["declared_capabilities"][1]["effects"]["custom_import_loaded"] is False
    )
    assert registry["external_retriever_readiness"]["status"] == "blocked_policy_only"
    assert registry["external_retriever_readiness"]["retriever_declaration_ids"] == [
        "local_docs"
    ]
    assert registry["external_retriever_readiness"]["live_retrievers_enabled"] is False
    assert (
        registry["external_retriever_readiness"]["external_retriever_execution_allowed"]
        is False
    )
    assert registry["custom_module_readiness"]["status"] == "blocked_policy_only"
    assert registry["custom_module_readiness"]["custom_declaration_ids"] == [
        "safe_helper"
    ]
    assert registry["custom_module_readiness"]["imports_enabled"] is False
    assert (
        registry["custom_module_readiness"]["custom_module_execution_allowed"] is False
    )


@pytest.mark.parametrize(
    "capabilities",
    [
        {"declarations": [{"id": "bad-name", "kind": "tool"}]},
        {"declarations": [{"id": "tool_a", "kind": "network_tool"}]},
        {"declarations": [{"id": "old_react", "kind": "react_v2"}]},
        {"declarations": [{"id": "old_pot", "kind": "program_of_thought"}]},
        {
            "declarations": [
                {"id": "tool_a", "kind": "custom_import", "import": "os.system;rm"}
            ]
        },
        {
            "declarations": [
                {"id": "dup", "kind": "tool"},
                {"id": "dup", "kind": "tool"},
            ]
        },
    ],
)
def test_capability_declarations_fail_closed(capabilities: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        ProgramIntent(
            name="InvalidCapabilityProgram",
            objective="Invalid capability declaration.",
            inputs=["question"],
            outputs=["answer"],
            capabilities=capabilities,
        )


def test_bounded_react_contract_is_conditionally_materializable() -> None:
    contract = capability_contract_for_primitive("ReAct")

    assert contract["capability_id"] == "dspy.primitive.ReAct"
    assert contract["status"] == "conditionally_materializable_with_adapter"
    assert contract["materializable"] is False
    assert contract["conditional_materializable"] is True
    assert contract["materialization_policy"]["react_loop_allowed"] is True
    assert contract["allowed_topology_kinds"] == [
        "pipeline",
        "router",
        "retrieve_then_answer",
        "extract_transform_validate",
        "generate_critique_revise",
    ]
    assert contract["effects"]["provider_called"] is False


def test_react_module_capability_ref_materializes_only_with_empty_tools() -> None:
    ok_ref = module_capability_ref(
        {"id": "reasoner", "primitive": "ReAct", "react": {"tools": [], "max_iters": 2}}
    )
    assert ok_ref["materializable"] is True
    assert ok_ref["status"] == "materializable_with_empty_tools"
    assert ok_ref["runtime_binding"] == "generated_bounded_react_no_tools"

    blocked_ref = module_capability_ref(
        {
            "id": "reasoner",
            "primitive": "ReAct",
            "react": {"tools": ["unsafe"], "max_iters": 2},
        }
    )
    assert blocked_ref["materializable"] is False
    assert blocked_ref["status"] == "declared_only_not_materializable"
    assert blocked_ref["runtime_binding"] == "none"


def test_retriever_primitive_contract_requires_bounded_inline_adapter() -> None:
    contract = capability_contract_for_primitive("Retriever")

    assert contract["capability_id"] == "dspy.primitive.Retriever"
    assert contract["status"] == "conditionally_materializable_with_adapter"
    assert contract["materializable"] is False
    assert contract["conditional_materializable"] is True
    assert contract["allowed_topology_kinds"] == [
        "pipeline",
        "router",
        "retrieve_then_answer",
        "extract_transform_validate",
        "generate_critique_revise",
    ]
    assert (
        contract["materialization_policy"]["bounded_inline_retriever_adapter_allowed"]
        is True
    )
    assert (
        contract["materialization_policy"]["local_corpus_snapshot_adapter_allowed"]
        is True
    )
    assert (
        contract["materialization_policy"]["live_external_retriever_binding_allowed"]
        is False
    )
    assert contract["materialization_policy"]["retriever_binding_allowed"] is False
    assert contract["effects"]["provider_called"] is False
