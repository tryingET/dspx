---
summary: "Operating contract for graduated DSPy 3.5 dspy.ReAct with structured History, typed submit tool, and bounded pure/local tools."
read_when:
  - "Using or modifying DSPy 3.5 ReAct, ReAct JSON History persistence, bounded pure/local tool execution, or retiring ReActV2/ProgramOfThought shims."
type: "reference"
---

# DSPy 3.5 Graduated `dspy.ReAct` (`dspx.services.program_react`)

## 1. Graduated `dspy.ReAct` Runtime

- **Graduated `dspy.ReAct` only:** DSPx instantiates DSPy 3.5's graduated `dspy.ReAct` (never deprecated `dspy.ReActV2`). Every run uses `DSPxXMLAdapter` (`use_native_function_calling=True`) by default over DSPx's Wave 3 `DSPyTypedLMAdapter` / `DSPxLM15Engine`.
- **Typed `submit` tool:** Output fields declared on the signature define DSPy 3.5's built-in `submit` tool schema and type validation; `"submit"` is reserved and rejected if supplied by callers as a user tool. Both `"submit"` and `"forced_submit"` termination reasons are captured explicitly in `dspx-react-run-receipt-v1`.
- **Pickle-free JSON `dspy.History` (`dspx-react-history-v1`):** `save_react_history` / `load_react_history` persist and verify `dspy.History` (including structured `dspy.ToolCalls`, `dspy.ToolCallResults`, and `dspy.Reasoning` turns) with `0o600` private permissions, SHA-256 verification, symlink rejection, and zero pickle serialization.

## 2. Bounded Pure / Local-Read Tool Execution

- **Effect-class policy (`dspx.services.program_react_tools`):**
  - `effect_class="pure"` (default): deterministic in-memory helpers (`make_inline_lookup_tool` and pure callables) with zero network, filesystem, or subprocess effects.
  - `effect_class="local_read"`: symlink-checked, root-confined UTF-8 readers (`make_confined_local_read_tool`) requiring explicit `ReActConfig(allow_local_read=True)`.
  - Network, web, OpenAPI, filesystem-write, subprocess, and external-authority tools are rejected fail-closed before dispatch.
- **Call budgets and redaction:** Every wrapped tool enforces `max_tool_calls`, optional `per_tool_max_calls`, and `max_tool_output_chars`, sanitizes tool error messages, and records secret-free SHA-256 `ToolCallRecord` entries in `dspx-react-run-receipt-v1` alongside Wave 3's `lm15_context`.

## 3. Retired DSPy 3.3 Shims

- `dspy.ProgramOfThought` (removed in DSPy 3.5) and deprecated `dspy.ReActV2` are both denied unconditionally in generated-module static policy (`program_generated_policy.py`), and `program_runtime_outcomes.py` declares graduated `ReAct` typed `submit`/`forced_submit` outcome contracts.
