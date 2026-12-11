# summary: "Loads trusted GEPA programs and resolves their student I/O and optional hooks."
# read_when:
#   - "Changing trusted optimizer imports, student field discovery, or program hooks."

from __future__ import annotations

from _thread import RLock as ReentrantLock
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from dspx.services.python_import_guard import suppress_bytecode_writes

_PROGRAM_IMPORT_LOCK = ReentrantLock()


def _trusted_program_roots() -> List[Path]:
    from dspx.security import trusted_path_roots

    # Deliberately do not trust world-writable temp directories by default.
    # Tests and callers that generate programs outside the repo must opt in via
    # DSPX_TRUSTED_PROGRAM_ROOTS.
    return trusted_path_roots(env_var="DSPX_TRUSTED_PROGRAM_ROOTS")


def _require_trusted_program_path(program_path: Path) -> Path:
    from dspx.security import require_path_under_roots

    try:
        return require_path_under_roots(
            program_path, _trusted_program_roots(), label="Program path"
        )
    except ValueError as exc:
        raise ValueError(
            f"{exc}. Use DSPX_TRUSTED_PROGRAM_ROOTS to allow additional roots."
        ) from exc


def _import_program_module(program_path: Path) -> object:
    import importlib.util
    import sys

    program_path = _require_trusted_program_path(program_path)
    spec = importlib.util.spec_from_file_location(program_path.stem, program_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to import program module from {program_path}")
    with _PROGRAM_IMPORT_LOCK, suppress_bytecode_writes():
        mod = importlib.util.module_from_spec(spec)
        # Keep optimization observational over the trusted source candidate. The
        # imported program and sibling modules must not create __pycache__ there.
        previous_program_module = sys.modules.get(spec.name)
        sys.modules[spec.name] = mod
        program_dir = str(program_path.parent)
        inserted = False
        if program_dir not in sys.path:
            sys.path.insert(0, program_dir)
            inserted = True
        sibling_module_names = [
            path.stem
            for path in program_path.parent.glob("*.py")
            if path.stem != program_path.stem
        ]
        previous_siblings = {
            name: sys.modules.get(name) for name in sibling_module_names
        }
        # Generated programs import their siblings by generic process-global names
        # (module, signature). Evict any cached namesake first, or the program
        # binds a stranger's module instead of the file beside it.
        for name in sibling_module_names:
            sys.modules.pop(name, None)
        try:
            spec.loader.exec_module(mod)
        finally:
            if previous_program_module is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = previous_program_module
            if inserted:
                try:
                    sys.path.remove(program_dir)
                except ValueError:
                    pass
            for name in sibling_module_names:
                previous = previous_siblings.get(name)
                if previous is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = previous
        return mod


def _build_student(mod: object) -> object:
    if hasattr(mod, "build_student") and callable(getattr(mod, "build_student")):
        return getattr(mod, "build_student")()
    raise RuntimeError(
        "Program file must export build_student() -> dspy.Module for GEPA optimization"
    )


def _io_spec_from_program(mod: object) -> Optional[Tuple[List[str], List[str]]]:
    io_spec = getattr(mod, "io_spec", None)
    if io_spec is None or not callable(io_spec):
        return None
    spec = io_spec()
    if isinstance(spec, tuple) and len(spec) == 2:
        inputs, outputs = spec
        if isinstance(inputs, list) and isinstance(outputs, list):
            return inputs, outputs
    if isinstance(spec, dict):
        inputs = spec.get("inputs")
        outputs = spec.get("outputs")
        if isinstance(inputs, list) and isinstance(outputs, list):
            return inputs, outputs
    raise RuntimeError(
        "io_spec() must return (inputs: list[str], outputs: list[str]) or "
        "{'inputs': [...], 'outputs': [...]}."
    )


def _output_weights_from_program(mod: object) -> Optional[Dict[str, float]]:
    fn = getattr(mod, "output_weights", None)
    if fn is None or not callable(fn):
        return None
    raw = fn()
    if not isinstance(raw, dict):
        raise RuntimeError("output_weights() must return dict[str, float]")
    out: Dict[str, float] = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            raise RuntimeError("output_weights() keys must be strings")
        try:
            out[k] = float(v)
        except Exception as e:
            raise RuntimeError(f"output_weights[{k!r}] is not a float") from e
    return out


def _normalize_output_from_program(
    mod: object,
) -> Optional[Callable[[str, str, str, Optional[str], object], Tuple[str, str]]]:
    """
    Optional program hook:
      normalize_output(key, gold: str, pred: str, pred_name: str|None, pred_trace) -> (gold, pred)
    """
    fn = getattr(mod, "normalize_output", None)
    if fn is None or not callable(fn):
        return None
    return fn


def _reflective_dataset_enricher_from_program(
    mod: object,
) -> Optional[Callable[..., object]]:
    """Optional program hook implementing GEPA's ReflectiveDatasetEnricher protocol."""

    fn = getattr(mod, "enrich_reflective_dataset", None)
    if fn is None or not callable(fn):
        return None
    return fn


def _infer_io_from_student(student: object) -> Tuple[List[str], List[str]]:
    # We intentionally keep the first GEPA slice narrow:
    # require a `student.predict` with a DSPy signature for field discovery.
    predict = getattr(student, "predict", None)
    sig = getattr(predict, "signature", None)
    input_fields = getattr(sig, "input_fields", None)
    output_fields = getattr(sig, "output_fields", None)
    if not isinstance(input_fields, dict) or not isinstance(output_fields, dict):
        raise RuntimeError(
            "Student module must expose .predict.signature.input_fields/output_fields"
        )
    input_keys = [str(key) for key in input_fields.keys()]
    output_keys = [str(key) for key in output_fields.keys()]
    return input_keys, output_keys


def _resolve_program_io(
    mod: object,
    student: object,
    *,
    input_keys: Optional[List[str]],
    output_keys: Optional[List[str]],
    output_weights: Optional[Dict[str, float]],
) -> Tuple[List[str], List[str], Dict[str, float]]:
    inferred = _io_spec_from_program(mod) or _infer_io_from_student(student)
    inferred_inputs, inferred_outputs = inferred

    in_keys = list(input_keys or inferred_inputs)
    out_keys = list(output_keys or inferred_outputs)
    if not in_keys:
        raise ValueError(
            "No input keys detected; pass input_keys or implement io_spec()"
        )
    if not out_keys:
        raise ValueError(
            "No output keys detected; pass output_keys or implement io_spec()"
        )

    weights = dict(output_weights or {})
    prog_weights = _output_weights_from_program(mod)
    if prog_weights is not None:
        weights = dict(prog_weights)
    for k in list(weights.keys()):
        if k not in out_keys:
            raise ValueError(f"Unknown output key in weights: {k}")
    for k, v in list(weights.items()):
        try:
            weights[k] = float(v)
        except Exception as e:
            raise ValueError(f"Invalid weight for {k}: {v!r}") from e
        if weights[k] < 0:
            raise ValueError("output weights must be >= 0")

    return in_keys, out_keys, weights
