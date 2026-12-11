# summary: "Static AST verification and separate dspx-gepa-flex-state-v1 JSON persistence for opt-in dspy.Flex."
# read_when:
#   - "Changing dspy.Flex AST safety rules or dspx-gepa-flex-state-v1 save/load/apply contracts."

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from dspx.services.optimize_gepa_state import (
    assert_no_pickle_artifacts,
    optimizer_output_payload_inventory,
    sha256_file,
)
from dspx.services.optimize_gepa_state_schema import (
    MAX_STATE_BYTES,
    extract_gepa_state,
    validate_gepa_state,
)
from dspx.services.program_rlm_support import write_private_json_atomic
from dspx.services.program_snapshot_safety import (
    PROTECTED_BUILTIN_CALLS,
    PROTECTED_DENIED_ATTRIBUTES,
)

FLEX_STATE_SCHEMA_VERSION = "dspx-gepa-flex-state-v1"
FLEX_STATE_FILENAME = "gepa_flex_state.json"
FLEX_SERIALIZATION_MODE = "json_with_verified_sandboxed_module_src_no_pickle"
MAX_FLEX_MODULE_SRC_BYTES = 65_536
MAX_FLEX_SUBMODULES = 16

_ALLOWED_FLEX_IMPORT_ROOTS = frozenset(
    {"dspy", "json", "math", "re", "typing", "dataclasses"}
)
_ALLOWED_FLEX_DSPY_ATTRS = frozenset(
    {
        "ChainOfThought",
        "Example",
        "History",
        "InputField",
        "Module",
        "OutputField",
        "Predict",
        "Prediction",
        "RLM",
        "ReAct",
        "Reasoning",
        "Signature",
        "Tool",
        "ToolCalls",
    }
)
_DENIED_FLEX_CALL_NAMES = frozenset(
    {
        "__import__",
        "breakpoint",
        "compile",
        "delattr",
        "dir",
        "eval",
        "exec",
        "getattr",
        "globals",
        "input",
        "locals",
        "memoryview",
        "open",
        "setattr",
        "vars",
    }
)


class FlexOptInRequiredError(ValueError):
    """Raised when dspy.Flex execution or state persistence is requested without allow_flex=True."""


class FlexSourceSafetyError(ValueError):
    """Raised when candidate dspy.Flex module_src violates static AST safety policy."""


@dataclass(frozen=True)
class FlexSourceAudit:
    """Verified static AST audit metadata for one dspy.Flex module_src."""

    module_class_name: str
    source_sha256: str
    byte_length: int
    dspy_primitives_used: tuple[str, ...]
    ast_verified: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "module_class_name": self.module_class_name,
            "source_sha256": self.source_sha256,
            "byte_length": self.byte_length,
            "dspy_primitives_used": list(self.dspy_primitives_used),
            "ast_verified": self.ast_verified,
        }


def require_flex_opt_in(allow_flex: bool, *, action: str) -> None:
    if allow_flex is not True:
        raise FlexOptInRequiredError(
            f"dspy.Flex {action} is disabled by default; pass allow_flex=True explicitly"
        )


def _check_attr_chain(node: ast.Attribute, primitives: set[str]) -> None:
    attr = node.attr
    if attr in PROTECTED_DENIED_ATTRIBUTES or (
        attr.startswith("__") and attr.endswith("__") and attr != "__init__"
    ):
        raise FlexSourceSafetyError(
            f"forbidden attribute access in Flex source: {attr}"
        )
    if isinstance(node.value, ast.Name) and node.value.id == "dspy":
        if attr not in _ALLOWED_FLEX_DSPY_ATTRS:
            raise FlexSourceSafetyError(
                f"disallowed dspy attribute in Flex source: dspy.{attr}"
            )
        primitives.add(f"dspy.{attr}")


def verify_flex_module_source(module_src: str) -> FlexSourceAudit:
    """Statically verify candidate dspy.Flex module_src before binding or persistence."""

    if type(module_src) is not str or not module_src.strip():
        raise FlexSourceSafetyError("Flex module_src must be a non-empty string")
    raw_bytes = module_src.encode("utf-8")
    if len(raw_bytes) > MAX_FLEX_MODULE_SRC_BYTES:
        raise FlexSourceSafetyError(
            f"Flex module_src exceeds {MAX_FLEX_MODULE_SRC_BYTES}-byte limit"
        )
    try:
        tree = ast.parse(module_src)
    except SyntaxError as exc:
        raise FlexSourceSafetyError(f"Flex module_src syntax error: {exc.msg}") from exc

    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    with_forward = [
        cls
        for cls in classes
        if any(
            isinstance(body_node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and body_node.name == "forward"
            for body_node in cls.body
        )
    ]
    if not with_forward:
        raise FlexSourceSafetyError(
            "Flex module_src must define a dspy.Module subclass with a forward() method"
        )
    module_class_name = with_forward[0].name
    primitives: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root not in _ALLOWED_FLEX_IMPORT_ROOTS:
                    raise FlexSourceSafetyError(
                        f"disallowed import in Flex source: {alias.name}"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                raise FlexSourceSafetyError(
                    "relative imports are disallowed in Flex source"
                )
            root = node.module.split(".", 1)[0]
            if root not in _ALLOWED_FLEX_IMPORT_ROOTS:
                raise FlexSourceSafetyError(
                    f"disallowed from-import in Flex source: {node.module}"
                )
            if root == "dspy":
                for alias in node.names:
                    if alias.name not in _ALLOWED_FLEX_DSPY_ATTRS:
                        raise FlexSourceSafetyError(
                            f"disallowed dspy import in Flex source: {alias.name}"
                        )
                    primitives.add(f"dspy.{alias.name}")
        elif isinstance(node, ast.Attribute):
            _check_attr_chain(node, primitives)
        elif isinstance(node, ast.Name):
            if node.id in _DENIED_FLEX_CALL_NAMES or node.id in {
                "__builtins__",
                "__loader__",
                "__spec__",
            }:
                raise FlexSourceSafetyError(
                    f"forbidden identifier in Flex source: {node.id}"
                )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                name = node.func.id
                if name in _DENIED_FLEX_CALL_NAMES:
                    raise FlexSourceSafetyError(
                        f"forbidden call in Flex source: {name}"
                    )
                if name.startswith("__") and name not in PROTECTED_BUILTIN_CALLS:
                    raise FlexSourceSafetyError(
                        f"forbidden dunder call in Flex source: {name}"
                    )

    return FlexSourceAudit(
        module_class_name=module_class_name,
        source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        byte_length=len(raw_bytes),
        dspy_primitives_used=tuple(sorted(primitives)),
        ast_verified=True,
    )


def enumerate_flex_modules(program: Any) -> dict[str, Any]:
    """Return {path: dspy.Flex} for all dspy.Flex submodules on program."""

    import dspy

    flex_type = getattr(dspy, "Flex", None)
    if flex_type is None:
        return {}
    found: dict[str, Any] = {}
    if isinstance(program, flex_type):
        found["self"] = program
        return found
    named_sub = getattr(program, "named_sub_modules", None)
    if callable(named_sub):
        for name, sub in named_sub():
            if isinstance(sub, flex_type):
                found[str(name)] = sub
    return found


def extract_flex_state(
    program: Any,
    *,
    allow_flex: bool = False,
    input_keys: Sequence[str],
    output_keys: Sequence[str],
    dspy_version: str,
    gepa_version: str | None,
) -> dict[str, Any]:
    """Extract verified dspx-gepa-flex-state-v1 JSON state (requires allow_flex=True)."""

    require_flex_opt_in(allow_flex, action="state extraction")
    flex_modules = enumerate_flex_modules(program)
    if not flex_modules:
        raise ValueError(
            "Program contains no dspy.Flex modules; use pure-data dspx-gepa-state-v1 instead"
        )
    if len(flex_modules) > MAX_FLEX_SUBMODULES:
        raise ValueError(f"Program exceeds {MAX_FLEX_SUBMODULES} dspy.Flex submodules")

    flex_entries: list[dict[str, Any]] = []
    for path, flex_mod in sorted(flex_modules.items()):
        src = getattr(flex_mod, "module_src", None)
        if not isinstance(src, str):
            raise FlexSourceSafetyError(f"Flex module '{path}' has no bound module_src")
        audit = verify_flex_module_source(src)
        max_calls = getattr(flex_mod, "_max_predictor_calls", None)
        flex_entries.append(
            {
                "name": path,
                "module_src": src,
                "source_sha256": audit.source_sha256,
                "audit": audit.to_dict(),
                "max_predictor_calls": (
                    int(max_calls) if isinstance(max_calls, int) else None
                ),
            }
        )

    named_predictors_fn = getattr(program, "named_predictors", None)
    has_plain_predictors = bool(
        callable(named_predictors_fn) and list(named_predictors_fn())
    )
    plain_state: dict[str, Any] | None = None
    if has_plain_predictors:
        # Build a proxy carrying only non-Flex predictors so pure-data validation runs cleanly.
        class _PlainProxy:
            def named_predictors(self) -> list[tuple[str, Any]]:
                assert callable(named_predictors_fn)
                return list(named_predictors_fn())

        plain_state = extract_gepa_state(
            _PlainProxy(),
            input_keys=input_keys,
            output_keys=output_keys,
            dspy_version=dspy_version,
            gepa_version=gepa_version,
        )

    return {
        "schema_version": FLEX_STATE_SCHEMA_VERSION,
        "serialization": FLEX_SERIALIZATION_MODE,
        "contains_sandboxed_module_src": True,
        "allow_flex_opt_in_required": True,
        "authority_status": "advisory_local_evidence_only",
        "dspy_version": str(dspy_version),
        "gepa_version": str(gepa_version) if gepa_version is not None else None,
        "io": {"inputs": list(input_keys), "outputs": list(output_keys)},
        "flex_modules": flex_entries,
        "predictor_state": plain_state,
    }


def validate_flex_state(
    raw: Mapping[str, Any], *, allow_flex: bool = False
) -> dict[str, Any]:
    """Strictly validate a dspx-gepa-flex-state-v1 payload and re-audit every module_src."""

    require_flex_opt_in(allow_flex, action="state validation")
    if not isinstance(raw, Mapping):
        raise ValueError("Flex state payload must be a JSON object")
    if raw.get("schema_version") != FLEX_STATE_SCHEMA_VERSION:
        raise ValueError("Flex state schema_version mismatch")
    if raw.get("serialization") != FLEX_SERIALIZATION_MODE:
        raise ValueError("Flex state serialization mismatch")
    if raw.get("contains_sandboxed_module_src") is not True:
        raise ValueError("Flex state must declare contains_sandboxed_module_src=True")
    if raw.get("allow_flex_opt_in_required") is not True:
        raise ValueError("Flex state must declare allow_flex_opt_in_required=True")

    entries = raw.get("flex_modules")
    if (
        not isinstance(entries, list)
        or not entries
        or len(entries) > MAX_FLEX_SUBMODULES
    ):
        raise ValueError("Flex state flex_modules must be a bounded non-empty list")

    validated_entries: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("Flex module entry must be an object")
        name = entry.get("name")
        src = entry.get("module_src")
        expected_sha = entry.get("source_sha256")
        if type(name) is not str or not name.strip() or name in seen_names:
            raise ValueError(f"Invalid or duplicate Flex module name: {name!r}")
        seen_names.add(name)
        if type(src) is not str:
            raise FlexSourceSafetyError(
                f"Flex module '{name}' module_src must be a string"
            )
        audit = verify_flex_module_source(src)
        if expected_sha != audit.source_sha256:
            raise FlexSourceSafetyError(
                f"Flex module '{name}' source_sha256 does not match module_src"
            )
        validated_entries.append(
            {
                "name": name,
                "module_src": src,
                "source_sha256": audit.source_sha256,
                "audit": audit.to_dict(),
                "max_predictor_calls": entry.get("max_predictor_calls"),
            }
        )

    predictor_state = raw.get("predictor_state")
    if predictor_state is not None:
        predictor_state = validate_gepa_state(predictor_state)

    return {
        **dict(raw),
        "flex_modules": validated_entries,
        "predictor_state": predictor_state,
    }


def save_flex_state(
    program: Any,
    *,
    out_dir: Path,
    allow_flex: bool = False,
    input_keys: Sequence[str],
    output_keys: Sequence[str],
    dspy_version: str,
    gepa_version: str | None = None,
) -> dict[str, Any]:
    """Persist opt-in dspx-gepa-flex-state-v1 JSON + advisory manifest (zero pickle)."""

    require_flex_opt_in(allow_flex, action="state persistence")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    assert_no_pickle_artifacts(out_dir)

    state = extract_flex_state(
        program,
        allow_flex=True,
        input_keys=input_keys,
        output_keys=output_keys,
        dspy_version=dspy_version,
        gepa_version=gepa_version,
    )
    state_path = out_dir / FLEX_STATE_FILENAME
    write_private_json_atomic(state_path, state, label="Flex state file")
    assert_no_pickle_artifacts(out_dir)
    state_sha = sha256_file(state_path)

    manifest: dict[str, Any] = {
        "schema_version": "dspx-gepa-flex-manifest-v1",
        "authority_status": "advisory_local_evidence_only",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "contains_sandboxed_module_src": True,
        "allow_flex_opt_in_required": True,
        "serialization": FLEX_SERIALIZATION_MODE,
        "state_schema_version": FLEX_STATE_SCHEMA_VERSION,
        "state_file": FLEX_STATE_FILENAME,
        "state_sha256": state_sha,
        "flex_module_hashes": {
            entry["name"]: entry["source_sha256"] for entry in state["flex_modules"]
        },
        "output_payload": optimizer_output_payload_inventory(out_dir),
    }
    write_private_json_atomic(
        out_dir / "manifest.json", manifest, label="Flex state manifest"
    )
    return manifest


def load_flex_state(
    out_dir: Path, *, allow_flex: bool = False, verify_manifest: bool = True
) -> dict[str, Any]:
    """Load, integrity-verify, and statically re-audit dspx-gepa-flex-state-v1."""

    require_flex_opt_in(allow_flex, action="state loading")
    root = Path(out_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Flex state directory not found: {root}")
    assert_no_pickle_artifacts(root)
    state_path = root / FLEX_STATE_FILENAME
    if state_path.is_symlink() or not state_path.is_file():
        raise FileNotFoundError(f"Flex state file not found: {state_path}")
    if state_path.stat().st_size > MAX_STATE_BYTES:
        raise ValueError(f"Flex state file exceeds {MAX_STATE_BYTES}-byte limit")

    if verify_manifest:
        manifest_path = root / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("Flex state manifest.json missing")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("contains_sandboxed_module_src") is not True:
            raise ValueError("Flex manifest missing contains_sandboxed_module_src=True")
        if manifest.get("state_sha256") != sha256_file(state_path):
            raise ValueError("Flex state SHA-256 does not match manifest")
        if dict(
            manifest.get("output_payload", {})
        ) != optimizer_output_payload_inventory(root):
            raise ValueError("Flex output payload inventory drifted from manifest")

    raw = json.loads(state_path.read_text(encoding="utf-8"))
    return validate_flex_state(raw, allow_flex=True)


def apply_flex_state(
    program: Any, state: Mapping[str, Any], *, allow_flex: bool = False
) -> Any:
    """Apply validated dspx-gepa-flex-state-v1 onto a matching program with AST re-audit."""

    from dspx.services.optimize_gepa_state import apply_gepa_state

    require_flex_opt_in(allow_flex, action="state application")
    validated = validate_flex_state(state, allow_flex=True)
    flex_modules = enumerate_flex_modules(program)
    expected_names = {entry["name"] for entry in validated["flex_modules"]}
    if set(flex_modules) != expected_names:
        raise ValueError(
            f"Flex module topology mismatch: expected={sorted(expected_names)} "
            f"actual={sorted(flex_modules)}"
        )
    for entry in validated["flex_modules"]:
        flex_mod = flex_modules[entry["name"]]
        flex_mod.load_state(
            {"module_src": entry["module_src"]}, allow_unsafe_lm_state=False
        )
    if validated.get("predictor_state") is not None:
        apply_gepa_state(program, validated["predictor_state"])
    return program
