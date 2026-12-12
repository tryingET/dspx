# summary: "Renders pure-Python pickle-free GEPA candidate program surfaces compatible with static surface safety and protected snapshots."
# read_when:
#   - "Changing pure-Python GEPA candidate code generation, runtime state verification, or snapshot-membrane compatibility."

from __future__ import annotations

import ast
from collections.abc import Mapping
from typing import Any

from dspx.services.optimize_gepa_state import (
    GEPA_STATE_FILENAME,
    GEPA_STATE_SCHEMA_VERSION,
    validate_gepa_state,
)

GEPA_PICKLE_FREE_RENDERER = "gepa_pickle_free_state_materializer"


def classify_gepa_materialization_state(
    *,
    state_present: bool,
    behavior_status: str | None,
    behavior_results_present: bool,
) -> dict[str, Any]:
    if not state_present:
        mode = "artifact_only_missing_gepa_state"
        reason: str | None = "missing_pickle_free_gepa_state"
    elif behavior_status != "passed" or not behavior_results_present:
        mode = "artifact_only_behavior_refresh_failed"
        reason = "behavior_refresh_failed"
    else:
        mode = "executable_state"
        reason = None
    return {
        "materialization_mode": mode,
        "executable": reason is None,
        "state_present": state_present,
        "non_executable_reason": reason,
    }


_APPLY_STATE_TEMPLATE = """\
def _apply_gepa_optimized_state(program: dspy.Module, state: dict[str, Any]) -> dspy.Module:
    predictors = dict(program.named_predictors())
    entries = state['predictors']
    expected_names = {entry['name'] for entry in entries}
    if set(predictors) != expected_names:
        raise RuntimeError('GEPA state predictors do not match base program topology')
    for entry in entries:
        predictor = predictors[entry['name']]
        sig = predictor.signature
        expected_fields = [field['name'] for field in entry['fields']]
        if list(sig.fields) != expected_fields:
            raise RuntimeError('GEPA state signature fields do not match base predictor')
        for field in entry['fields']:
            extra = sig.fields[field['name']].json_schema_extra
            actual_type = extra.get('__dspy_field_type') if isinstance(extra, dict) else None
            if actual_type != field['field_type']:
                raise RuntimeError('GEPA state signature field type does not match base predictor')
        sig = sig.with_instructions(entry['instructions'])
        for field in entry['fields']:
            fname = field['name']
            extra = sig.fields[fname].json_schema_extra
            actual_prefix = extra.get('prefix') if isinstance(extra, dict) else None
            actual_desc = extra.get('desc') if isinstance(extra, dict) else None
            if actual_prefix != field['prefix'] or actual_desc != field['desc']:
                sig = sig.with_updated_fields(
                    fname, prefix=field['prefix'], desc=field['desc']
                )
        predictor.signature = sig
        demos = []
        for demo in entry['demos']:
            example = dspy.Example(dict(demo['values']))
            input_keys = demo['input_keys']
            if input_keys:
                example = example.with_inputs(*input_keys)
            demos.append(example)
        predictor.demos = demos
    return program
"""

_RUNTIME_HELPERS_TEMPLATE = """\
def assembly_manifest_path() -> Path:
    return Path(__file__).with_name('manifest.json')


def optimizer_output_path() -> Path:
    return Path(__file__).with_name(GEPA_OPTIMIZER_OUTPUT_DIR)


def load_manifest() -> dict[str, Any]:
    path = assembly_manifest_path()
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _receipt_manifest_hash() -> str:
    path = Path(str(assembly_manifest_path()) + '.meta.json')
    if not path.exists():
        return ''
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return ''
    if not isinstance(payload, dict):
        return ''
    value = payload.get('hash') or payload.get('output_hash')
    return str(value) if value else ''


def _sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _current_manifest_hash() -> str:
    path = assembly_manifest_path()
    return _sha256_file(path) if path.exists() else ''


def _manifest_hash() -> str:
    return _receipt_manifest_hash() or _current_manifest_hash()


def program_observability_tags() -> dict[str, str]:
    manifest = load_manifest()
    assembly = manifest.get('candidate_assembly')
    if not isinstance(assembly, dict):
        assembly = {}
    tags = {
        'program.name': str(intent_summary().get('name') or ''),
        'program.assembly_id': str(assembly.get('assembly_id') or ''),
        'program.candidate_id': str(assembly.get('candidate_id') or ''),
    }
    manifest_hash = _manifest_hash()
    if manifest_hash:
        tags['program.manifest_hash'] = manifest_hash
    return {key: value for key, value in tags.items() if value}


def configure_observability(
    *,
    run_name: str = 'program-runtime',
    run_kind: str = 'program-runtime',
) -> bool:
    try:
        from dspx.tracing import enable_mlflow_from_env, ensure_run_with_standard_tags, get_mlflow

        enable_mlflow_from_env()
        if get_mlflow() is None:
            return False
        extra_tags = program_observability_tags()
        if run_kind in {'program-runtime', 'program-eval'} and not extra_tags.get('program.assembly_id'):
            return False
        return ensure_run_with_standard_tags(
            'program',
            template_version=PROGRAM_TEMPLATE_VERSION,
            run_name=run_name,
            run_kind=run_kind,
            output_basename='program.py',
            output_hash=_manifest_hash(),
            extra=extra_tags,
        )
    except Exception:
        return False


def end_observability_run(started: bool, *, status: str = 'FINISHED') -> None:
    if not started:
        return
    try:
        from dspx.tracing import get_mlflow

        mlflow = get_mlflow()
        if mlflow is not None:
            try:
                mlflow.end_run(status=status)
            except TypeError:
                mlflow.end_run()
    except Exception:
        pass


def _active_mlflow():
    try:
        from dspx.tracing import get_mlflow

        mlflow = get_mlflow()
        if mlflow is None or mlflow.active_run() is None:
            return None
        return mlflow
    except Exception:
        return None


def _set_observability_status(status: str, *, error: Exception | None = None) -> None:
    mlflow = _active_mlflow()
    if mlflow is None:
        return
    try:
        mlflow.set_tag('program.runtime.status', status)
    except Exception:
        pass
    try:
        mlflow.log_metric('program.runtime.error', 1.0 if error is not None else 0.0)
    except Exception:
        pass
    if error is not None:
        try:
            mlflow.set_tag('program.runtime.error_type', type(error).__name__)
        except Exception:
            pass


def _optimizer_payload_inventory(root: Path) -> dict[str, Any]:
    import hashlib

    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise RuntimeError(f'GEPA optimizer output contains symlink: {path}')
        if not path.is_file():
            continue
        if path.suffix.lower() in FORBIDDEN_PICKLE_SUFFIXES:
            raise RuntimeError(f'GEPA optimizer output contains forbidden pickle artifact: {path.name}')
        rel = path.relative_to(root).as_posix()
        if rel == 'manifest.json':
            continue
        files.append({'path': rel, 'sha256': _sha256_file(path), 'size_bytes': path.stat().st_size})
    tree_text = json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return {
        'hash_algorithm': 'sha256',
        'tree_hash': hashlib.sha256(tree_text.encode('utf-8')).hexdigest(),
        'files': files,
    }


def verify_optimizer_output() -> dict[str, Any]:
    root = optimizer_output_path()
    manifest_path = root / 'manifest.json'
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise RuntimeError('GEPA optimizer manifest cannot be read before load') from exc
    if not isinstance(manifest, dict):
        raise RuntimeError('GEPA optimizer manifest must be a JSON object before load')
    candidate_manifest = load_manifest()
    gepa_refinement = candidate_manifest.get('gepa_refinement')
    if not isinstance(gepa_refinement, dict):
        raise RuntimeError('GEPA candidate manifest is missing GEPA lineage before load')
    expected_manifest_hash = str(gepa_refinement.get('gepa_optimizer_manifest_sha256') or '')
    if not expected_manifest_hash:
        raise RuntimeError('GEPA candidate manifest is missing optimizer manifest hash before load')
    if _sha256_file(manifest_path) != expected_manifest_hash:
        raise RuntimeError('GEPA optimizer manifest hash changed before load')
    declared = manifest.get('output_payload')
    if not isinstance(declared, dict) or declared.get('hash_algorithm') != 'sha256':
        raise RuntimeError('GEPA optimizer payload inventory is missing before load')
    actual = _optimizer_payload_inventory(root)
    declared_files = declared.get('files')
    if not isinstance(declared_files, list) or not declared_files:
        raise RuntimeError('GEPA optimizer payload inventory is empty before load')
    declared_by_path = {str(item.get('path')): item for item in declared_files if isinstance(item, dict)}
    actual_by_path = {str(item['path']): item for item in actual['files']}
    if set(declared_by_path) != set(actual_by_path):
        raise RuntimeError('GEPA optimizer payload file set changed before load')
    for rel, actual_item in actual_by_path.items():
        declared_item = declared_by_path[rel]
        if declared_item.get('sha256') != actual_item.get('sha256'):
            raise RuntimeError('GEPA optimizer payload hash changed before load')
        if declared_item.get('size_bytes') != actual_item.get('size_bytes'):
            raise RuntimeError('GEPA optimizer payload size changed before load')
    if declared.get('tree_hash') != actual.get('tree_hash'):
        raise RuntimeError('GEPA optimizer payload tree hash changed before load')
    if GEPA_OPTIMIZED_STATE is None or not GEPA_STATE_SHA256:
        raise RuntimeError('GEPA optimizer output is missing validated pickle-free state (gepa_state.json); pickle loading is disabled')
    state_path = root / GEPA_STATE_FILENAME
    if state_path.is_symlink() or not state_path.is_file():
        raise RuntimeError('GEPA pickle-free state file is missing before load')
    if _sha256_file(state_path) != GEPA_STATE_SHA256:
        raise RuntimeError('GEPA pickle-free state hash changed before load')
    gepa_block = manifest.get('gepa')
    if isinstance(gepa_block, dict) and isinstance(gepa_block.get('state_artifact'), dict):
        if gepa_block['state_artifact'].get('sha256') != GEPA_STATE_SHA256:
            raise RuntimeError('GEPA optimizer manifest state_artifact hash mismatch before load')
    parsed_state = json.loads(state_path.read_text(encoding='utf-8'))
    if parsed_state != GEPA_OPTIMIZED_STATE:
        raise RuntimeError('GEPA pickle-free state content drifted from materialized literal before load')
    return GEPA_OPTIMIZED_STATE
"""


def _extract_base_program_factory(
    base_program_code: str | None,
) -> tuple[str, bool, bool]:
    """Return (factory_callable_name, needs_module_student_import, defines_factory_class)."""

    if not base_program_code:
        return "build_module_student", True, False
    try:
        tree = ast.parse(base_program_code)
    except SyntaxError:
        return "build_module_student", False, False

    defined_classes = {
        node.name for node in tree.body if isinstance(node, ast.ClassDef)
    }
    imported_names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "module":
            for alias in node.names:
                imported_names.add(alias.asname or alias.name)

    for node in reversed(tree.body):
        if isinstance(node, ast.FunctionDef) and node.name == "build_program":
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Return)
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Name)
                    and not stmt.value.args
                    and not stmt.value.keywords
                ):
                    factory = stmt.value.func.id
                    if factory in defined_classes:
                        return factory, False, True
                    if factory in imported_names:
                        return factory, False, False
    return "build_module_student", "build_module_student" not in imported_names, False


def _intent_summary_block(
    name: str, quality_criteria: list[Any], *, state_present: bool
) -> str:
    mode = "executable_state" if state_present else "artifact_only_missing_gepa_state"
    schema_expr = "GEPA_STATE_SCHEMA_VERSION" if state_present else "None"
    return (
        "def intent_summary() -> dict[str, object]:\n"
        "    return {\n"
        f"        'name': {name!r},\n"
        "        'objective': OBJECTIVE,\n"
        "        'constraints': list(CONSTRAINTS),\n"
        "        'metric': METRIC,\n"
        f"        'quality_criteria': {quality_criteria!r},\n"
        "        'io': io_spec(),\n"
        "        'materialization_scope': {\n"
        "            'topology_materialized': True,\n"
        f"            'current_renderer': {GEPA_PICKLE_FREE_RENDERER!r},\n"
        "            'pickle_free': True,\n"
        f"            'state_present': {state_present!r},\n"
        f"            'materialization_mode': {mode!r},\n"
        f"            'state_schema_version': {schema_expr},\n"
        "        },\n"
        "    }\n"
    )


def render_pickle_free_gepa_program_code(
    intent: Mapping[str, Any],
    *,
    state: Mapping[str, Any] | None = None,
    state_sha256: str | None = None,
    base_program_code: str | None = None,
    protected_snapshot: bool = False,
) -> str:
    """Render a pure-Python GEPA candidate program with zero pickle loading."""

    name = str(intent.get("name") or "IntentProgram")
    objective = str(intent.get("objective") or "")
    constraints = list(intent.get("constraints") or [])
    metric = str(intent.get("metric") or "unspecified")
    quality_criteria = list(intent.get("quality_criteria") or [])
    factory_name, needs_student_import, defines_factory_class = (
        _extract_base_program_factory(base_program_code)
    )
    include_base_prefix = base_program_code is not None and (
        not protected_snapshot or defines_factory_class
    )
    if not include_base_prefix and factory_name == "build_module_student":
        needs_student_import = True

    validated_state = validate_gepa_state(state) if state is not None else None
    normalized_sha = str(state_sha256 or "").strip()
    if validated_state is not None and not normalized_sha:
        raise ValueError("state_sha256 is required when GEPA state is provided")
    import_line = (
        "from module import build_student as build_module_student, io_spec, normalize_output, output_weights"
        if needs_student_import
        else "from module import io_spec, normalize_output, output_weights"
    )

    common_consts = [
        f"OBJECTIVE = {objective!r}",
        f"CONSTRAINTS = {constraints!r}",
        f"METRIC = {metric!r}",
        "PROGRAM_TEMPLATE_VERSION = 'program-candidate-assembly-v1'",
    ]
    state_consts = [
        f"GEPA_STATE_FILENAME = {GEPA_STATE_FILENAME!r}",
        f"GEPA_STATE_SCHEMA_VERSION = {GEPA_STATE_SCHEMA_VERSION!r}",
        f"GEPA_STATE_SHA256 = {normalized_sha!r}",
        f"GEPA_OPTIMIZED_STATE = {validated_state!r}",
    ]
    student_fn = [
        "def build_student(*, use_cot: bool = False) -> dspy.Module:",
        "    _ = use_cot",
        "    return build_program()",
    ]
    if protected_snapshot:
        if validated_state is None:
            raise ValueError(
                "protected_snapshot materialization requires validated pickle-free GEPA state"
            )
        lines = [
            "from typing import Any",
            "",
            "import dspy",
            "",
            import_line,
            "",
            *common_consts,
            *state_consts,
            "",
            "",
            _APPLY_STATE_TEMPLATE.rstrip(),
            "",
            "",
            "def build_program() -> dspy.Module:",
            f"    return _apply_gepa_optimized_state({factory_name}(), GEPA_OPTIMIZED_STATE)",
            "",
            "",
            *student_fn,
            "",
            "",
            _intent_summary_block(name, quality_criteria, state_present=True),
        ]
    else:
        lines = [
            "import json",
            "from pathlib import Path",
            "from typing import Any",
            "",
            "import dspy",
            "",
            import_line,
            "",
            *common_consts,
            "GEPA_OPTIMIZER_OUTPUT_DIR = 'gepa_optimizer_output'",
            *state_consts,
            "FORBIDDEN_PICKLE_SUFFIXES = ('.pkl', '.pickle', '.dill')",
            "",
            "",
            _RUNTIME_HELPERS_TEMPLATE.rstrip(),
            "",
            "",
            _APPLY_STATE_TEMPLATE.rstrip(),
            "",
            "",
            "def build_program() -> dspy.Module:",
            "    state = verify_optimizer_output()",
            f"    return _apply_gepa_optimized_state({factory_name}(), state)",
            "",
            "",
            *student_fn,
            "",
            "",
            "def run_with_observability(**inputs: object) -> dspy.Prediction:",
            "    started = configure_observability(run_name='program-runtime', run_kind='program-runtime')",
            "    end_status = 'FINISHED'",
            "    try:",
            "        prediction = build_program()(**inputs)",
            "        _set_observability_status('passed')",
            "        return prediction",
            "    except Exception as exc:",
            "        end_status = 'FAILED'",
            "        _set_observability_status('failed', error=exc)",
            "        raise",
            "    finally:",
            "        end_observability_run(started, status=end_status)",
            "",
            "",
            _intent_summary_block(
                name, quality_criteria, state_present=validated_state is not None
            ),
        ]
    rendered = "\n".join(lines)
    if not include_base_prefix or base_program_code is None:
        return rendered
    return base_program_code.rstrip() + "\n\n" + rendered
