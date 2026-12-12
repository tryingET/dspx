# summary: "Persists, verifies, loads, and applies pickle-free JSON GEPA predictor state."
# read_when:
#   - "Changing GEPA state file persistence, manifest verification, or state-to-module reconstruction."

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dspx.services.optimize_gepa_program import (
    _build_student,
    _import_program_module,
    _require_trusted_program_path,
)
from dspx.services.optimize_gepa_state_schema import (
    FORBIDDEN_PICKLE_SUFFIXES,
    GEPA_METADATA_FILENAME,
    GEPA_SERIALIZATION_MODE,
    GEPA_STATE_FILENAME,
    GEPA_STATE_SCHEMA_VERSION,
    GEPAStateError,
    MAX_MANIFEST_BYTES,
    MAX_STATE_BYTES,
    assert_no_pickle_artifacts,
    extract_gepa_state,
    find_forbidden_pickle_files,
    validate_gepa_state,
)

__all__ = [
    "FORBIDDEN_PICKLE_SUFFIXES",
    "GEPA_METADATA_FILENAME",
    "GEPA_SERIALIZATION_MODE",
    "GEPA_STATE_FILENAME",
    "GEPA_STATE_SCHEMA_VERSION",
    "GEPAStateError",
    "apply_gepa_state",
    "assert_no_pickle_artifacts",
    "extract_gepa_state",
    "find_forbidden_pickle_files",
    "load_gepa_program",
    "load_gepa_state",
    "optimizer_output_payload_inventory",
    "save_gepa_state",
    "sha256_file",
    "validate_gepa_state",
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def optimizer_output_payload_inventory(root: Path) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise GEPAStateError(f"GEPA optimizer output contains a symlink: {path}")
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "manifest.json":
            continue
        files.append(
            {
                "path": rel,
                "sha256": sha256_file(path),
                "size_bytes": path.stat().st_size,
            }
        )
    tree_text = json.dumps(
        files, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return {
        "hash_algorithm": "sha256",
        "tree_hash": hashlib.sha256(tree_text.encode("utf-8")).hexdigest(),
        "files": files,
        "excludes": ["manifest.json"],
    }


def save_gepa_state(
    compiled: Any,
    *,
    out_dir: Path,
    input_keys: Sequence[str],
    output_keys: Sequence[str],
    dspy_version: str,
    gepa_version: str | None,
    dspx_version: str | None = None,
) -> dict[str, Any]:
    """Persist validated pickle-free GEPA state and dependency metadata to out_dir."""

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    assert_no_pickle_artifacts(out_dir)

    state = extract_gepa_state(
        compiled,
        input_keys=input_keys,
        output_keys=output_keys,
        dspy_version=dspy_version,
        gepa_version=gepa_version,
    )
    state_text = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    state_bytes = state_text.encode("utf-8")
    if len(state_bytes) > MAX_STATE_BYTES:
        raise GEPAStateError(
            f"Serialized GEPA state exceeds {MAX_STATE_BYTES}-byte limit"
        )
    (out_dir / GEPA_STATE_FILENAME).write_bytes(state_bytes)
    state_sha256 = hashlib.sha256(state_bytes).hexdigest()

    metadata = {
        "dependency_versions": {
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "dspy": str(dspy_version),
            "gepa": str(gepa_version) if gepa_version is not None else None,
            "dspx": str(dspx_version) if dspx_version is not None else None,
        },
        "serialization": GEPA_SERIALIZATION_MODE,
        "state_schema_version": GEPA_STATE_SCHEMA_VERSION,
        "state_file": GEPA_STATE_FILENAME,
        "state_sha256": state_sha256,
    }
    metadata_text = (
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )
    (out_dir / GEPA_METADATA_FILENAME).write_text(metadata_text, encoding="utf-8")
    assert_no_pickle_artifacts(out_dir)

    return {
        "schema_version": GEPA_STATE_SCHEMA_VERSION,
        "serialization": GEPA_SERIALIZATION_MODE,
        "path": GEPA_STATE_FILENAME,
        "sha256": state_sha256,
        "size_bytes": len(state_bytes),
        "predictor_count": len(state["predictors"]),
        "demo_count": sum(len(item["demos"]) for item in state["predictors"]),
    }


def _verify_manifest_for_state(out_dir: Path, state_path: Path) -> dict[str, Any]:
    manifest_path = out_dir / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise GEPAStateError(f"GEPA optimizer manifest not found: {manifest_path}")
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise GEPAStateError(
            f"GEPA optimizer manifest exceeds size limit: {manifest_path}"
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GEPAStateError(
            f"GEPA optimizer manifest is not valid JSON: {manifest_path}"
        ) from exc
    if not isinstance(manifest, dict):
        raise GEPAStateError("GEPA optimizer manifest must be a JSON object")

    declared = manifest.get("output_payload")
    if not isinstance(declared, Mapping) or declared.get("hash_algorithm") != "sha256":
        raise GEPAStateError("GEPA optimizer manifest is missing sha256 output_payload")
    if dict(declared) != optimizer_output_payload_inventory(out_dir):
        raise GEPAStateError("GEPA optimizer payload inventory does not match manifest")

    gepa_block = manifest.get("gepa")
    if not isinstance(gepa_block, Mapping):
        raise GEPAStateError("GEPA optimizer manifest is missing gepa section")
    artifact = gepa_block.get("state_artifact")
    if not isinstance(artifact, Mapping):
        raise GEPAStateError("GEPA optimizer manifest is missing gepa.state_artifact")
    if (
        artifact.get("schema_version") != GEPA_STATE_SCHEMA_VERSION
        or artifact.get("serialization") != GEPA_SERIALIZATION_MODE
        or artifact.get("path") != GEPA_STATE_FILENAME
    ):
        raise GEPAStateError("GEPA manifest state_artifact contract mismatch")
    if artifact.get("sha256") != sha256_file(state_path):
        raise GEPAStateError(
            "GEPA state file hash does not match manifest state_artifact"
        )
    return manifest


def _resolve_non_symlink_dir(out_dir: Path) -> Path:
    raw = Path(out_dir).expanduser()
    if raw.is_symlink():
        raise GEPAStateError(
            f"GEPA optimizer output directory cannot be a symlink: {raw}"
        )
    return raw.resolve()


def _is_valid_sha256_hex(value: str) -> bool:
    return len(value) == 64 and all(ch in "0123456789abcdefABCDEF" for ch in value)


def load_gepa_state(out_dir: Path, *, verify_manifest: bool = True) -> dict[str, Any]:
    """Load and strictly validate pickle-free GEPA state from an optimizer output dir."""

    root = _resolve_non_symlink_dir(out_dir)
    if not root.exists() or not root.is_dir():
        raise GEPAStateError(f"GEPA optimizer output directory not found: {root}")
    assert_no_pickle_artifacts(root)

    state_path = root / GEPA_STATE_FILENAME
    if state_path.is_symlink() or not state_path.is_file():
        raise GEPAStateError(f"Pickle-free GEPA state file not found: {state_path}")
    if state_path.stat().st_size > MAX_STATE_BYTES:
        raise GEPAStateError(
            f"GEPA state file exceeds {MAX_STATE_BYTES}-byte limit: {state_path}"
        )
    if verify_manifest:
        _verify_manifest_for_state(root, state_path)

    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GEPAStateError(
            f"GEPA state file is not valid JSON: {state_path}"
        ) from exc
    return validate_gepa_state(raw)


def apply_gepa_state(program: Any, state: Mapping[str, Any]) -> Any:
    """Apply validated pickle-free GEPA state onto a freshly constructed dspy.Module."""

    import dspy

    validated = validate_gepa_state(state)
    named_predictors_fn = getattr(program, "named_predictors", None)
    if not callable(named_predictors_fn):
        raise GEPAStateError("Base program does not expose named_predictors()")
    predictors = dict(named_predictors_fn())
    entries = validated["predictors"]
    expected_names = {entry["name"] for entry in entries}
    if set(predictors) != expected_names:
        raise GEPAStateError(
            "GEPA state predictors do not match base program topology: "
            f"expected={sorted(expected_names)} actual={sorted(predictors)}"
        )

    for entry in entries:
        predictor = predictors[entry["name"]]
        sig = predictor.signature
        expected_fields = [field["name"] for field in entry["fields"]]
        if list(sig.fields) != expected_fields:
            raise GEPAStateError(
                f"GEPA state fields for predictor '{entry['name']}' do not match base signature"
            )
        for field in entry["fields"]:
            extra = getattr(sig.fields[field["name"]], "json_schema_extra", None)
            actual_type = (
                extra.get("__dspy_field_type") if isinstance(extra, Mapping) else None
            )
            if actual_type != field["field_type"]:
                raise GEPAStateError(
                    f"GEPA state field_type mismatch for '{entry['name']}.{field['name']}'"
                )
        sig = sig.with_instructions(entry["instructions"])
        for field in entry["fields"]:
            fname = field["name"]
            extra = getattr(sig.fields[fname], "json_schema_extra", None)
            actual_prefix = extra.get("prefix") if isinstance(extra, Mapping) else None
            actual_desc = extra.get("desc") if isinstance(extra, Mapping) else None
            if actual_prefix != field["prefix"] or actual_desc != field["desc"]:
                sig = sig.with_updated_fields(
                    fname, prefix=field["prefix"], desc=field["desc"]
                )
        predictor.signature = sig
        demos: list[Any] = []
        for demo in entry["demos"]:
            example = dspy.Example(dict(demo["values"]))
            if demo["input_keys"]:
                example = example.with_inputs(*demo["input_keys"])
            demos.append(example)
        predictor.demos = demos
    return program


def load_gepa_program(
    out_dir: Path,
    *,
    program_path: Path | None = None,
    verify_manifest: bool = True,
) -> Any:
    """Reconstruct an optimized dspy.Module from trusted source + pickle-free JSON state."""

    root = _resolve_non_symlink_dir(out_dir)
    state = load_gepa_state(root, verify_manifest=verify_manifest)
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink():
        raise GEPAStateError(
            f"GEPA optimizer manifest cannot be a symlink: {manifest_path}"
        )
    manifest: dict[str, Any] | None = None
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if program_path is not None:
        resolved_program = _require_trusted_program_path(Path(program_path))
    else:
        if not isinstance(manifest, dict) or not isinstance(
            manifest.get("program"), dict
        ):
            raise GEPAStateError(
                "GEPA optimizer manifest missing program path; pass program_path explicitly"
            )
        raw_path = str(manifest["program"].get("path") or "").strip()
        if not raw_path:
            raise GEPAStateError("GEPA optimizer manifest program.path is empty")
        resolved_program = _require_trusted_program_path(Path(raw_path))

    if verify_manifest:
        if not isinstance(manifest, dict) or not isinstance(
            manifest.get("program"), dict
        ):
            raise GEPAStateError(
                "GEPA optimizer manifest is missing required program.sha256"
            )
        expected_sha = str(manifest["program"].get("sha256") or "").strip()
        if not _is_valid_sha256_hex(expected_sha):
            raise GEPAStateError(
                "GEPA optimizer manifest is missing a valid program.sha256"
            )
        if sha256_file(resolved_program) != expected_sha.lower():
            raise GEPAStateError(
                "Trusted source program SHA-256 does not match GEPA optimizer manifest"
            )

    mod = _import_program_module(resolved_program)
    student = _build_student(mod)
    return apply_gepa_state(student, state)
