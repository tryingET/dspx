# summary: "Runs a graduated DSPy 3.5 ReAct question-answering agent with bounded pure/local tools."
# read_when:
#   - "Changing agent signatures, provider setup, tool resolution, iteration limits, or answer extraction."

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import dspy

from dspx.config_loader import load_config_env
from dspx.dspy_adapter import default_dspy_adapter
from dspx.services.program_react import (
    ReActConfig,
    ReActRunResult,
    resolve_bounded_registry_tools,
    run_bounded_react,
)
from dspx.tracing import enable_mlflow_from_env

from ..provider_registry import create_from_env
from ..tools.registry import ensure_default_tools, get_tool


class AgentQuestionAnswer(dspy.Signature):
    """Answer a user question with optional tool use."""

    question: str = dspy.InputField(desc="user question")
    answer: str = dspy.OutputField(desc="agent answer")


def run(question: str, *, tools: Optional[List[str]] = None, max_iters: int = 3) -> str:
    """Run a graduated DSPy 3.5 ReAct agent with optional tools and XMLAdapter."""
    load_config_env()
    enable_mlflow_from_env()

    lm = create_from_env()
    dspy.configure(lm=lm, adapter=default_dspy_adapter())

    tool_fns = []
    if tools:
        ensure_default_tools()
        for name in tools:
            try:
                tool_fns.append(get_tool(name))
            except KeyError:
                continue

    agent = dspy.ReAct(AgentQuestionAnswer, tools=tool_fns, max_iters=max_iters)
    pred = agent(question=question)
    return getattr(pred, "answer", str(pred))


def run_bounded(
    question: str,
    *,
    tools: Optional[List[str]] = None,
    max_iters: int = 3,
    allow_local_read: bool = False,
    history_path: Path | None = None,
    save_history_path: Path | None = None,
    receipt_path: Path | None = None,
) -> ReActRunResult:
    """Run the graduated DSPy 3.5 ReAct agent through bounded pure/local tool and History custody."""
    load_config_env()
    enable_mlflow_from_env()

    lm = create_from_env()
    bounded_tools = (
        resolve_bounded_registry_tools(tools, allow_local_read=allow_local_read)
        if tools
        else []
    )
    return run_bounded_react(
        AgentQuestionAnswer,
        inputs={"question": question},
        config=ReActConfig(max_iters=max_iters, allow_local_read=allow_local_read),
        tools=bounded_tools,
        lm=lm,
        history_path=history_path,
        save_history_path=save_history_path,
        receipt_path=receipt_path,
    )
