# summary: "Defines and strictly validates the closed pickle-free GEPA JSON state schema."
# read_when:
#   - "Changing GEPA state schema fields, size/depth bounds, pickle rejection, or predictor extraction."

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

GEPA_STATE_FILENAME = "gepa_state.json"
GEPA_METADATA_FILENAME = "metadata.json"
GEPA_STATE_SCHEMA_VERSION = "dspx-gepa-state-v1"
GEPA_SERIALIZATION_MODE = "json_only_no_pickle"
FORBIDDEN_PICKLE_SUFFIXES = frozenset({".pkl", ".pickle", ".dill"})

MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_PREDICTORS = 128
_MAX_FIELDS_PER_PREDICTOR = 128
_MAX_DEMOS_PER_PREDICTOR = 256
_MAX_STRING_CHARS = 128 * 1024
_MAX_JSON_DEPTH = 16
_MAX_CONTAINER_ITEMS = 1024

_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "serialization",
        "dspy_version",
        "gepa_version",
        "io",
        "predictors",
    }
)
_IO_KEYS = frozenset({"inputs", "outputs"})
_PREDICTOR_KEYS = frozenset({"name", "instructions", "fields", "demos"})
_FIELD_KEYS = frozenset({"name", "field_type", "prefix", "desc"})
_DEMO_KEYS = frozenset({"values", "input_keys"})
_ALLOWED_FIELD_TYPES = frozenset({"input", "output"})


class GEPAStateError(ValueError):
    """Raised when pickle-free GEPA state is missing, malformed, tampered, or unsafe."""


def find_forbidden_pickle_files(root: Path) -> list[str]:
    """Return sorted relative POSIX paths for any pickle-family files under root."""

    found: list[str] = []
    if not root.exists() or not root.is_dir():
        return found
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise GEPAStateError(f"GEPA optimizer output contains a symlink: {path}")
        if path.is_file() and path.suffix.lower() in FORBIDDEN_PICKLE_SUFFIXES:
            found.append(path.relative_to(root).as_posix())
    return found


def assert_no_pickle_artifacts(
    root: Path, *, label: str = "GEPA optimizer output"
) -> None:
    if root.is_symlink():
        raise GEPAStateError(f"{label} root must not be a symlink: {root}")
    pickles = find_forbidden_pickle_files(root)
    if pickles:
        raise GEPAStateError(
            f"{label} contains forbidden pickle artifact(s): {', '.join(pickles)}; "
            "pickle loading is disabled for trusted-local GEPA admission"
        )


def _require_str(
    value: object,
    *,
    label: str,
    allow_empty: bool = False,
    max_chars: int = _MAX_STRING_CHARS,
) -> str:
    if type(value) is not str:
        raise GEPAStateError(f"{label} must be a string")
    if not allow_empty and not value.strip():
        raise GEPAStateError(f"{label} must be a non-empty string")
    if len(value) > max_chars:
        raise GEPAStateError(f"{label} exceeds {max_chars}-character limit")
    return value


def _validate_json_value(value: object, *, label: str, depth: int = 0) -> Any:
    if depth > _MAX_JSON_DEPTH:
        raise GEPAStateError(f"{label} exceeds maximum JSON nesting depth")
    if value is None or type(value) is bool or type(value) is int:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise GEPAStateError(f"{label} must be a finite number")
        return value
    if type(value) is str:
        if len(value) > _MAX_STRING_CHARS:
            raise GEPAStateError(f"{label} exceeds {_MAX_STRING_CHARS}-character limit")
        return value
    if isinstance(value, list):
        if len(value) > _MAX_CONTAINER_ITEMS:
            raise GEPAStateError(f"{label} exceeds {_MAX_CONTAINER_ITEMS} items")
        return [
            _validate_json_value(item, label=f"{label}[{idx}]", depth=depth + 1)
            for idx, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        if len(value) > _MAX_CONTAINER_ITEMS:
            raise GEPAStateError(f"{label} exceeds {_MAX_CONTAINER_ITEMS} entries")
        return {
            _require_str(k, label=f"{label} key", max_chars=256): _validate_json_value(
                v, label=f"{label}.{k}", depth=depth + 1
            )
            for k, v in value.items()
        }
    raise GEPAStateError(
        f"{label} contains non-JSON-primitive object of type {type(value).__name__}"
    )


def _assert_no_flex_submodules(compiled: Any) -> None:
    flex_type: type[Any] | None = None
    try:
        from dspy.predict.flex import Flex

        flex_type = Flex
    except Exception:
        flex_type = None
    for iterator_name in ("named_parameters", "named_submodules"):
        iterator = getattr(compiled, iterator_name, None)
        if not callable(iterator):
            continue
        for name, sub in iterator():
            if (flex_type is not None and isinstance(sub, flex_type)) or (
                type(sub).__name__ == "Flex"
            ):
                raise GEPAStateError(
                    f"dspy.Flex dynamic code submodule '{name}' is not supported by "
                    "pickle-free GEPA state persistence"
                )


def _extract_demo_record(demo: object, *, label: str) -> dict[str, Any]:
    to_dict = getattr(demo, "toDict", None)
    if callable(to_dict):
        candidate = to_dict()
        if not isinstance(candidate, Mapping):
            raise GEPAStateError(f"{label}.toDict() must return a mapping")
        raw_values = candidate
        raw_ik = getattr(demo, "_input_keys", None)
        input_keys = (
            []
            if raw_ik is None
            else sorted(
                _require_str(k, label=f"{label} input key", max_chars=256)
                for k in raw_ik
            )
        )
    elif isinstance(demo, Mapping):
        raw_values = demo
        input_keys = []
    else:
        raise GEPAStateError(
            f"{label} must be a dspy.Example or JSON mapping, got {type(demo).__name__}"
        )
    values = _validate_json_value(raw_values, label=f"{label}.values")
    if not isinstance(values, dict):
        raise GEPAStateError(f"{label}.values must be a JSON object")
    unknown = [key for key in input_keys if key not in values]
    if unknown:
        raise GEPAStateError(
            f"{label}.input_keys contains keys absent from values: {unknown}"
        )
    return {"values": values, "input_keys": input_keys}


def extract_gepa_state(
    compiled: Any,
    *,
    input_keys: Sequence[str],
    output_keys: Sequence[str],
    dspy_version: str,
    gepa_version: str | None,
) -> dict[str, Any]:
    """Extract schema-validated, pickle-free prompt/demo state from a compiled module."""

    _assert_no_flex_submodules(compiled)
    named_predictors_fn = getattr(compiled, "named_predictors", None)
    if not callable(named_predictors_fn):
        raise GEPAStateError("Compiled program does not expose named_predictors()")
    named_predictors = list(named_predictors_fn())
    if not named_predictors:
        raise GEPAStateError("Compiled program exposes no named predictors")

    predictors: list[dict[str, Any]] = []
    for pred_name, predictor in sorted(named_predictors, key=lambda item: str(item[0])):
        name = _require_str(pred_name, label="predictor name", max_chars=256)
        signature = getattr(predictor, "signature", None)
        if signature is None:
            raise GEPAStateError(f"Predictor '{name}' has no signature")
        instructions = _require_str(
            getattr(signature, "instructions", None),
            label=f"predictor '{name}' instructions",
            allow_empty=True,
        )
        raw_fields = getattr(signature, "fields", None)
        if not isinstance(raw_fields, Mapping) or not raw_fields:
            raise GEPAStateError(f"Predictor '{name}' signature exposes no fields")
        fields: list[dict[str, str]] = []
        for field_name, field_info in raw_fields.items():
            fname = _require_str(
                field_name, label=f"predictor '{name}' field name", max_chars=256
            )
            extra = getattr(field_info, "json_schema_extra", None)
            if not isinstance(extra, Mapping):
                raise GEPAStateError(
                    f"Predictor '{name}' field '{fname}' missing metadata"
                )
            fields.append(
                {
                    "name": fname,
                    "field_type": _require_str(
                        extra.get("__dspy_field_type"),
                        label=f"predictor '{name}' field '{fname}' field_type",
                        max_chars=32,
                    ),
                    "prefix": _require_str(
                        extra.get("prefix", ""),
                        label=f"predictor '{name}' field '{fname}' prefix",
                        allow_empty=True,
                        max_chars=512,
                    ),
                    "desc": _require_str(
                        extra.get("desc", ""),
                        label=f"predictor '{name}' field '{fname}' desc",
                        allow_empty=True,
                    ),
                }
            )
        raw_demos = getattr(predictor, "demos", None)
        raw_demos = [] if raw_demos is None else raw_demos
        if not isinstance(raw_demos, list):
            raise GEPAStateError(f"Predictor '{name}' demos must be a list")
        demos = [
            _extract_demo_record(demo, label=f"predictor '{name}' demo[{idx}]")
            for idx, demo in enumerate(raw_demos)
        ]
        predictors.append(
            {
                "name": name,
                "instructions": instructions,
                "fields": fields,
                "demos": demos,
            }
        )

    payload = {
        "schema_version": GEPA_STATE_SCHEMA_VERSION,
        "serialization": GEPA_SERIALIZATION_MODE,
        "dspy_version": str(dspy_version),
        "gepa_version": str(gepa_version) if gepa_version is not None else None,
        "io": {
            "inputs": [str(k) for k in input_keys],
            "outputs": [str(k) for k in output_keys],
        },
        "predictors": predictors,
    }
    return validate_gepa_state(payload)


def _as_str_mapping(value: object) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    return {str(key): item for key, item in value.items()}


def _validate_fields(name: str, raw_fields: object) -> list[dict[str, str]]:
    if not isinstance(raw_fields, list) or not raw_fields:
        raise GEPAStateError(f"Predictor '{name}' must declare at least one field")
    if len(raw_fields) > _MAX_FIELDS_PER_PREDICTOR:
        raise GEPAStateError(
            f"Predictor '{name}' exceeds {_MAX_FIELDS_PER_PREDICTOR} fields"
        )
    seen: set[str] = set()
    validated: list[dict[str, str]] = []
    for idx, raw_item in enumerate(raw_fields):
        raw = _as_str_mapping(raw_item)
        if raw is None or set(raw) != _FIELD_KEYS:
            raise GEPAStateError(f"Predictor '{name}' field[{idx}] keys must be exact")
        fname = _require_str(
            raw["name"], label=f"predictor '{name}' field[{idx}].name", max_chars=256
        )
        if fname in seen:
            raise GEPAStateError(f"Duplicate field '{fname}' in predictor '{name}'")
        seen.add(fname)
        ftype = _require_str(
            raw["field_type"],
            label=f"predictor '{name}' field '{fname}' field_type",
            max_chars=32,
        )
        if ftype not in _ALLOWED_FIELD_TYPES:
            raise GEPAStateError(
                f"Predictor '{name}' field '{fname}' invalid field_type: {ftype!r}"
            )
        validated.append(
            {
                "name": fname,
                "field_type": ftype,
                "prefix": _require_str(
                    raw["prefix"],
                    label=f"predictor '{name}' field '{fname}' prefix",
                    allow_empty=True,
                    max_chars=512,
                ),
                "desc": _require_str(
                    raw["desc"],
                    label=f"predictor '{name}' field '{fname}' desc",
                    allow_empty=True,
                ),
            }
        )
    return validated


def _validate_demos(name: str, raw_demos: object) -> list[dict[str, Any]]:
    if not isinstance(raw_demos, list):
        raise GEPAStateError(f"Predictor '{name}' demos must be a list")
    if len(raw_demos) > _MAX_DEMOS_PER_PREDICTOR:
        raise GEPAStateError(
            f"Predictor '{name}' exceeds {_MAX_DEMOS_PER_PREDICTOR} demos"
        )
    validated: list[dict[str, Any]] = []
    for idx, raw_item in enumerate(raw_demos):
        raw = _as_str_mapping(raw_item)
        if raw is None or set(raw) != _DEMO_KEYS:
            raise GEPAStateError(f"Predictor '{name}' demo[{idx}] keys must be exact")
        values = _validate_json_value(
            raw["values"], label=f"predictor '{name}' demo[{idx}].values"
        )
        if not isinstance(values, dict):
            raise GEPAStateError(
                f"Predictor '{name}' demo[{idx}].values must be an object"
            )
        raw_ik = raw["input_keys"]
        if not isinstance(raw_ik, list):
            raise GEPAStateError(
                f"Predictor '{name}' demo[{idx}].input_keys must be a list"
            )
        seen_ik: set[str] = set()
        ik_list: list[str] = []
        for key in raw_ik:
            k = _require_str(
                key, label=f"predictor '{name}' demo[{idx}].input_keys", max_chars=256
            )
            if k not in values:
                raise GEPAStateError(
                    f"Predictor '{name}' demo[{idx}].input_keys references missing key {k!r}"
                )
            if k in seen_ik:
                raise GEPAStateError(
                    f"Predictor '{name}' demo[{idx}].input_keys contains duplicate {k!r}"
                )
            seen_ik.add(k)
            ik_list.append(k)
        validated.append({"values": values, "input_keys": ik_list})
    return validated


def validate_gepa_state(payload: object) -> dict[str, Any]:
    """Strictly validate the closed pickle-free GEPA state schema."""

    data = _as_str_mapping(payload)
    if data is None or set(data) != _TOP_LEVEL_KEYS:
        raise GEPAStateError(
            "GEPA state payload must be a JSON object with exact keys: "
            + ", ".join(sorted(_TOP_LEVEL_KEYS))
        )
    if data["schema_version"] != GEPA_STATE_SCHEMA_VERSION:
        raise GEPAStateError(
            f"Unsupported GEPA state schema_version: {data['schema_version']!r}"
        )
    if data["serialization"] != GEPA_SERIALIZATION_MODE:
        raise GEPAStateError(
            f"GEPA state serialization must be {GEPA_SERIALIZATION_MODE!r}"
        )
    dspy_version = _require_str(
        data["dspy_version"], label="dspy_version", max_chars=64
    )
    raw_gepa = data["gepa_version"]
    gepa_version = (
        None
        if raw_gepa is None
        else _require_str(raw_gepa, label="gepa_version", max_chars=64)
    )
    raw_io = _as_str_mapping(data["io"])
    if raw_io is None or set(raw_io) != _IO_KEYS:
        raise GEPAStateError("GEPA state io must contain exact keys: inputs, outputs")
    io_in, io_out = raw_io["inputs"], raw_io["outputs"]
    if (
        not isinstance(io_in, list)
        or not io_in
        or not isinstance(io_out, list)
        or not io_out
    ):
        raise GEPAStateError(
            "GEPA state io.inputs and io.outputs must be non-empty lists"
        )
    raw_preds = data["predictors"]
    if not isinstance(raw_preds, list) or not raw_preds:
        raise GEPAStateError("GEPA state must contain at least one predictor")
    if len(raw_preds) > _MAX_PREDICTORS:
        raise GEPAStateError(f"GEPA state exceeds {_MAX_PREDICTORS} predictors")

    seen_preds: set[str] = set()
    predictors: list[dict[str, Any]] = []
    for idx, raw_pred_item in enumerate(raw_preds):
        raw_pred = _as_str_mapping(raw_pred_item)
        if raw_pred is None or set(raw_pred) != _PREDICTOR_KEYS:
            raise GEPAStateError(
                f"GEPA state predictor[{idx}] keys must be exact: "
                + ", ".join(sorted(_PREDICTOR_KEYS))
            )
        name = _require_str(
            raw_pred["name"], label=f"predictor[{idx}].name", max_chars=256
        )
        if name in seen_preds:
            raise GEPAStateError(f"Duplicate predictor name in GEPA state: {name!r}")
        seen_preds.add(name)
        predictors.append(
            {
                "name": name,
                "instructions": _require_str(
                    raw_pred["instructions"],
                    label=f"predictor '{name}' instructions",
                    allow_empty=True,
                ),
                "fields": _validate_fields(name, raw_pred["fields"]),
                "demos": _validate_demos(name, raw_pred["demos"]),
            }
        )

    return {
        "schema_version": GEPA_STATE_SCHEMA_VERSION,
        "serialization": GEPA_SERIALIZATION_MODE,
        "dspy_version": dspy_version,
        "gepa_version": gepa_version,
        "io": {
            "inputs": [
                _require_str(k, label="io.inputs item", max_chars=256) for k in io_in
            ],
            "outputs": [
                _require_str(k, label="io.outputs item", max_chars=256) for k in io_out
            ],
        },
        "predictors": predictors,
    }
