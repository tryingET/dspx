# summary: "Unit, snapshot-safety, and negative security tests for pickle-free GEPA state and pure-Python candidate materialization."
# read_when:
#   - "Changing pickle-free GEPA state persistence, validation, pure-Python rendering, or foundry closure acceptance."

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import dspy
import pytest

from dspx.services.optimize_gepa_materializer import (
    GEPA_PICKLE_FREE_RENDERER,
    render_pickle_free_gepa_program_code,
)
from dspx.services.optimize_gepa_state import (
    GEPA_SERIALIZATION_MODE,
    GEPA_STATE_FILENAME,
    GEPA_STATE_SCHEMA_VERSION,
    GEPAStateError,
    apply_gepa_state,
    extract_gepa_state,
    load_gepa_program,
    load_gepa_state,
    optimizer_output_payload_inventory,
    save_gepa_state,
    sha256_file,
    validate_gepa_state,
)
from dspx.services.program_intent import ProgramIntent
from dspx.services.program_runtime_episode import (
    _verify_generated_program_surfaces_safety,
    validate_generated_program_snapshot_sources,
)
from dspx.services.program_service import materialize_program_from_intent
from dspx.services.program_surfaces import (
    render_module_surface,
    render_signature_surface,
)


class _QASig(dspy.Signature):
    """Answer concisely."""

    question: str = dspy.InputField(desc="Input question")
    answer: str = dspy.OutputField(desc="Short answer")


class _TwoStageModule(dspy.Module):
    def __init__(self) -> None:
        super().__init__()
        self.direct = dspy.Predict(_QASig)
        self.reasoned = dspy.ChainOfThought(_QASig)

    def forward(self, question: str) -> dspy.Prediction:
        return self.reasoned(question=question)


def test_extract_save_load_apply_roundtrip_multi_predictor_with_demos_and_fields(
    tmp_path: Path,
) -> None:
    compiled = _TwoStageModule()
    direct_sig = compiled.direct.signature
    assert direct_sig is not None
    compiled.direct.signature = (
        direct_sig.with_instructions("Optimized direct instruction.")
        .with_updated_fields("question", prefix="Q:", desc="Updated question desc")
        .with_updated_fields("answer", prefix="A:", desc="Updated answer desc")
    )
    compiled.direct.demos = [
        dspy.Example({"base": "kept", "question": "2+2?", "answer": "4"}).with_inputs(
            "question", "base"
        ),
        {"question": "3+3?", "answer": "6"},
    ]
    reasoned_sig = compiled.reasoned.predict.signature
    assert reasoned_sig is not None
    compiled.reasoned.predict.signature = reasoned_sig.with_instructions(
        "Optimized chain-of-thought instruction."
    )

    out_dir = tmp_path / "gepa-out"
    artifact = save_gepa_state(
        compiled,
        out_dir=out_dir,
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
        dspx_version="0.2.1",
    )
    assert artifact["schema_version"] == GEPA_STATE_SCHEMA_VERSION
    assert artifact["serialization"] == GEPA_SERIALIZATION_MODE
    assert artifact["path"] == GEPA_STATE_FILENAME
    assert artifact["predictor_count"] == 2
    assert artifact["demo_count"] == 2
    assert not list(out_dir.rglob("*.pkl"))
    assert (out_dir / "metadata.json").is_file()

    state = load_gepa_state(out_dir, verify_manifest=False)
    fresh = _TwoStageModule()
    apply_gepa_state(fresh, state)

    fresh_direct_sig = fresh.direct.signature
    assert fresh_direct_sig is not None
    assert fresh_direct_sig.instructions == "Optimized direct instruction."
    q_extra = fresh_direct_sig.fields["question"].json_schema_extra
    a_extra = fresh_direct_sig.fields["answer"].json_schema_extra
    assert isinstance(q_extra, dict) and isinstance(a_extra, dict)
    q_map = cast(dict[str, Any], q_extra)
    a_map = cast(dict[str, Any], a_extra)
    assert q_map["prefix"] == "Q:"
    assert q_map["desc"] == "Updated question desc"
    assert a_map["prefix"] == "A:"
    assert len(fresh.direct.demos) == 2
    assert fresh.direct.demos[0].toDict() == {
        "base": "kept",
        "question": "2+2?",
        "answer": "4",
    }
    assert sorted(fresh.direct.demos[0].inputs().keys()) == ["base", "question"]
    assert fresh.direct.demos[1].toDict() == {"question": "3+3?", "answer": "6"}
    fresh_reasoned_sig = fresh.reasoned.predict.signature
    assert fresh_reasoned_sig is not None
    assert fresh_reasoned_sig.instructions == "Optimized chain-of-thought instruction."


def test_extract_gepa_state_rejects_flex_submodule_and_non_json_demo() -> None:
    class _FakeFlex:
        pass

    _FakeFlex.__name__ = "Flex"

    class _FlexModule(dspy.Module):
        def __init__(self) -> None:
            super().__init__()
            self.predict = dspy.Predict(_QASig)

        def named_submodules(self):
            return [("flex_step", _FakeFlex())]

    with pytest.raises(GEPAStateError, match="dspy.Flex"):
        extract_gepa_state(
            _FlexModule(),
            input_keys=["question"],
            output_keys=["answer"],
            dspy_version="3.5.0",
            gepa_version="0.1.4",
        )

    bad_demo_module = _TwoStageModule()
    bad_demo_module.direct.demos = [{"question": object(), "answer": "bad"}]
    with pytest.raises(GEPAStateError, match="non-JSON-primitive"):
        extract_gepa_state(
            bad_demo_module,
            input_keys=["question"],
            output_keys=["answer"],
            dspy_version="3.5.0",
            gepa_version="0.1.4",
        )


def test_validate_gepa_state_rejects_malformed_and_unsafe_payloads() -> None:
    base = extract_gepa_state(
        _TwoStageModule(),
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )
    assert validate_gepa_state(base) == base

    extra_key = {**base, "unexpected": 1}
    with pytest.raises(GEPAStateError, match="exact keys"):
        validate_gepa_state(extra_key)

    bad_serialization = {**base, "serialization": "cloudpickle"}
    with pytest.raises(GEPAStateError, match="serialization"):
        validate_gepa_state(bad_serialization)

    bad_float = json.loads(json.dumps(base))
    bad_float["predictors"][0]["demos"] = [
        {
            "values": {"question": float("nan"), "answer": "x"},
            "input_keys": ["question"],
        }
    ]
    with pytest.raises(GEPAStateError, match="finite number"):
        validate_gepa_state(bad_float)

    bad_input_key = json.loads(json.dumps(base))
    bad_input_key["predictors"][0]["demos"] = [
        {"values": {"question": "hi", "answer": "ok"}, "input_keys": ["missing"]}
    ]
    with pytest.raises(GEPAStateError, match="missing key"):
        validate_gepa_state(bad_input_key)

    bad_field_type = json.loads(json.dumps(base))
    bad_field_type["predictors"][0]["fields"][0]["field_type"] = "exec"
    with pytest.raises(GEPAStateError, match="invalid field_type"):
        validate_gepa_state(bad_field_type)


def test_load_gepa_state_and_program_refuse_legacy_and_smuggled_pickles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    legacy_dir = tmp_path / "legacy-pickle-output"
    legacy_dir.mkdir()
    (legacy_dir / "program.pkl").write_bytes(b"not-executed-pickle-bytes")
    (legacy_dir / "metadata.json").write_text("{}", encoding="utf-8")

    with pytest.raises(GEPAStateError, match="forbidden pickle artifact"):
        load_gepa_state(legacy_dir, verify_manifest=False)
    with pytest.raises(GEPAStateError, match="forbidden pickle artifact"):
        load_gepa_program(legacy_dir, verify_manifest=False)

    compiled = _TwoStageModule()
    mixed_dir = tmp_path / "mixed-output"
    save_gepa_state(
        compiled,
        out_dir=mixed_dir,
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )
    (mixed_dir / "smuggled.dill").write_bytes(b"bad")
    with pytest.raises(GEPAStateError, match="forbidden pickle artifact"):
        load_gepa_state(mixed_dir, verify_manifest=False)


def test_load_gepa_program_enforces_trusted_root_and_source_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = tmp_path / "student.py"
    program_path.write_text(
        "\n".join(
            [
                "import dspy",
                "",
                "class Student(dspy.Module):",
                "    def __init__(self):",
                "        super().__init__()",
                "        self.predict = dspy.Predict('question -> answer')",
                "",
                "    def forward(self, question: str) -> dspy.Prediction:",
                "        return self.predict(question=question)",
                "",
                "def build_student() -> dspy.Module:",
                "    return Student()",
                "",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    from dspx.services.optimize_gepa_program import (
        _build_student,
        _import_program_module,
    )

    student = cast(Any, _build_student(_import_program_module(program_path)))
    student.predict.signature = student.predict.signature.with_instructions(
        "Be exact and concise."
    )
    out_dir = tmp_path / "opt-out"
    artifact = save_gepa_state(
        student,
        out_dir=out_dir,
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )
    manifest = {
        "program": {"path": str(program_path), "sha256": sha256_file(program_path)},
        "gepa": {"state_artifact": artifact},
        "output_payload": optimizer_output_payload_inventory(out_dir),
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    loaded = load_gepa_program(out_dir)
    assert loaded.predict.signature.instructions == "Be exact and concise."

    # Tampering source program must fail closed.
    program_path.write_text(
        program_path.read_text(encoding="utf-8") + "# drift\n", encoding="utf-8"
    )
    with pytest.raises(GEPAStateError, match="SHA-256 does not match"):
        load_gepa_program(out_dir)


def test_apply_gepa_state_rejects_topology_and_field_mismatches() -> None:
    state = extract_gepa_state(
        _TwoStageModule(),
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )

    class _OtherModule(dspy.Module):
        def __init__(self) -> None:
            super().__init__()
            self.other = dspy.Predict("question -> answer")

    with pytest.raises(GEPAStateError, match="predictors do not match"):
        apply_gepa_state(_OtherModule(), state)

    class _WrongFields(dspy.Module):
        def __init__(self) -> None:
            super().__init__()
            self.direct = dspy.Predict("prompt -> reply")
            self.reasoned = dspy.ChainOfThought(_QASig)

    with pytest.raises(GEPAStateError, match="do not match base signature"):
        apply_gepa_state(_WrongFields(), state)


def _load_py_module(module_name: str, file_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_render_pickle_free_gepa_program_passes_surface_and_protected_snapshot_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DSPX_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("MLFLOW_ENABLE", "0")

    intent = ProgramIntent(
        name="SnapshotSafeGepaProgram",
        objective="Classify support ticket urgency.",
        inputs=["ticket_text"],
        outputs=["urgency"],
        metric="exact_match",
    )
    artifact = materialize_program_from_intent(intent, outdir=tmp_path / "base")
    base_root = Path(artifact.root_path)
    signature_src, _ = render_signature_surface(intent)
    module_src, _ = render_module_surface(intent)

    previous_sig = sys.modules.get("signature")
    previous_mod = sys.modules.get("module")
    try:
        sig_mod = _load_py_module("signature", base_root / "signature.py")
        sys.modules["signature"] = sig_mod
        mod_mod = _load_py_module("module", base_root / "module.py")
        sys.modules["module"] = mod_mod
        student = mod_mod.build_student()
        student.predict.signature = student.predict.signature.with_instructions(
            "Return exactly high, medium, or low."
        )
        state = extract_gepa_state(
            student,
            input_keys=["ticket_text"],
            output_keys=["urgency"],
            dspy_version="3.5.0",
            gepa_version="0.1.4",
        )
        state_sha = hashlib.sha256(
            (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8")
        ).hexdigest()

        # 1. Standard candidate assembly surface safety
        standard_code = render_pickle_free_gepa_program_code(
            intent.model_dump(),
            state=state,
            state_sha256=state_sha,
            base_program_code=(base_root / "program.py").read_text(encoding="utf-8"),
            protected_snapshot=False,
        )
        for forbidden in (
            "dspy.load",
            "allow_pickle",
            "DSPX_ALLOW_UNSAFE_GEPA_PICKLE_SHA256",
            "load_state",
            "dump_state",
            ".open(",
        ):
            assert forbidden not in standard_code
        assert GEPA_PICKLE_FREE_RENDERER in standard_code
        (base_root / "program.py").write_text(standard_code, encoding="utf-8")
        _verify_generated_program_surfaces_safety(base_root)

        # 2. Protected snapshot membrane safety (Soomfon-compatible zero-FS mode)
        snapshot_code = render_pickle_free_gepa_program_code(
            intent.model_dump(),
            state=state,
            state_sha256=state_sha,
            base_program_code=None,
            protected_snapshot=True,
        )
        validate_generated_program_snapshot_sources(
            {"program": snapshot_code, "module": module_src, "signature": signature_src}
        )
        snapshot_path = tmp_path / "snapshot_program.py"
        snapshot_path.write_text(snapshot_code, encoding="utf-8")
        snap_mod = _load_py_module("snapshot_program", snapshot_path)
        rebuilt = snap_mod.build_program()
        assert (
            rebuilt.predict.signature.instructions
            == "Return exactly high, medium, or low."
        )
    finally:
        if previous_sig is None:
            sys.modules.pop("signature", None)
        else:
            sys.modules["signature"] = previous_sig
        if previous_mod is None:
            sys.modules.pop("module", None)
        else:
            sys.modules["module"] = previous_mod


def test_foundry_closure_optimizer_accepts_pickle_free_and_rejects_mixed_pickle(
    tmp_path: Path,
) -> None:
    import sys

    services_dir = str(
        Path(__file__).resolve().parents[1] / "packages/dspx-core/src/dspx/services"
    )
    if services_dir not in sys.path:
        sys.path.insert(0, services_dir)
    closure_gepa = importlib.import_module("program_foundry_closure_gepa")
    closure_io = importlib.import_module("program_foundry_closure_io")

    class _FakeSnapshot:
        def __init__(self, root: Path, files: dict[str, bytes]) -> None:
            out = root / "opt"
            out.mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                target = out / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            inv = optimizer_output_payload_inventory(out)
            (out / "manifest.json").write_text(
                json.dumps({"output_payload": inv}, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            self._files: dict[str, bytes] = {}
            self.aliases: dict[str, dict[str, Any]] = {}
            for path in sorted(out.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                data = path.read_bytes()
                self._files[rel] = data
                self.aliases[rel] = {"path": rel}

        def read(self, path: str, expected_sha: str | None = None) -> bytes:
            data = self._files[path]
            if expected_sha is not None:
                assert hashlib.sha256(data).hexdigest() == expected_sha
            return data

        def hash(self, path: str) -> str:
            return hashlib.sha256(self._files[path]).hexdigest()

        def json(self, path: str) -> dict[str, Any]:
            return json.loads(self._files[path].decode("utf-8"))

    # Pure pickle-free GEPA payload passes.
    snap = _FakeSnapshot(
        tmp_path / "pf",
        {"gepa_state.json": b"{}\n", "metadata.json": b"{}\n"},
    )
    manifest, digest = closure_gepa.optimizer(snap, "opt")
    assert manifest["output_payload"]["hash_algorithm"] == "sha256"
    assert len(digest) == 64

    # Historical sealed pickle payload still verifies read-only (never unpickled).
    legacy_snap = _FakeSnapshot(
        tmp_path / "legacy",
        {"program.pkl": b"sealed-never-loaded", "metadata.json": b"{}\n"},
    )
    _, legacy_digest = closure_gepa.optimizer(legacy_snap, "opt")
    assert len(legacy_digest) == 64

    # Mixed smuggling (gepa_state.json + stray pickle-family file) is rejected.
    mixed_snap = _FakeSnapshot(
        tmp_path / "mixed",
        {
            "gepa_state.json": b"{}\n",
            "metadata.json": b"{}\n",
            "extra.dill": b"bad",
        },
    )
    with pytest.raises(closure_io.Rejected, match="optimizer_missing_payload"):
        closure_gepa.optimizer(mixed_snap, "opt")


def test_render_pickle_free_gepa_program_supports_pipeline_topology_class(
    tmp_path: Path,
) -> None:
    base_program_code = "\n".join(
        [
            "import dspy",
            "",
            "class CustomPipelineProgram(dspy.Module):",
            "    def __init__(self) -> None:",
            "        super().__init__()",
            "        self.step_one = dspy.Predict('question -> draft')",
            "        self.step_two = dspy.Predict('draft -> answer')",
            "",
            "def build_program() -> dspy.Module:",
            "    return CustomPipelineProgram()",
            "",
        ]
    )
    base_path = tmp_path / "base_pipeline.py"
    base_path.write_text(base_program_code, encoding="utf-8")
    base_mod = _load_py_module("base_pipeline", base_path)
    base_prog = base_mod.build_program()
    base_prog.step_one.signature = base_prog.step_one.signature.with_instructions(
        "Step one optimized."
    )
    base_prog.step_two.signature = base_prog.step_two.signature.with_instructions(
        "Step two optimized."
    )
    state = extract_gepa_state(
        base_prog,
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )
    state_sha = hashlib.sha256(
        (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8")
    ).hexdigest()
    rendered = render_pickle_free_gepa_program_code(
        {"name": "CustomPipeline", "objective": "Two-step QA", "metric": "exact"},
        state=state,
        state_sha256=state_sha,
        base_program_code=base_program_code,
        protected_snapshot=True,
    )
    assert "CustomPipelineProgram()" in rendered
    assert "dspy.load" not in rendered

    fake_module = ModuleType("module")
    fake_module.__dict__.update(
        {
            "io_spec": lambda: {"inputs": ["question"], "outputs": ["answer"]},
            "normalize_output": lambda key, g, p, *a: (g, p),
            "output_weights": lambda: {"answer": 1.0},
        }
    )
    previous = sys.modules.get("module")
    sys.modules["module"] = fake_module
    try:
        rendered_path = tmp_path / "rendered_pipeline.py"
        rendered_path.write_text(rendered, encoding="utf-8")
        run_mod = _load_py_module("rendered_pipeline", rendered_path)
        rebuilt = run_mod.build_program()
        assert rebuilt.step_one.signature.instructions == "Step one optimized."
        assert rebuilt.step_two.signature.instructions == "Step two optimized."
    finally:
        if previous is None:
            sys.modules.pop("module", None)
        else:
            sys.modules["module"] = previous


def test_load_gepa_program_rejects_missing_program_sha256_and_symlink_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program_path = tmp_path / "student.py"
    clean_source = "\n".join(
        [
            "import dspy",
            "",
            "class Student(dspy.Module):",
            "    def __init__(self):",
            "        super().__init__()",
            "        self.predict = dspy.Predict('question -> answer')",
            "",
            "    def forward(self, question: str) -> dspy.Prediction:",
            "        return self.predict(question=question)",
            "",
            "def build_student() -> dspy.Module:",
            "    return Student()",
            "",
        ]
    )
    program_path.write_text(clean_source, encoding="utf-8")
    monkeypatch.setenv("DSPX_TRUSTED_PROGRAM_ROOTS", str(tmp_path))
    from dspx.services.optimize_gepa_program import (
        _build_student,
        _import_program_module,
    )

    student = cast(Any, _build_student(_import_program_module(program_path)))
    out_dir = tmp_path / "opt-out"
    artifact = save_gepa_state(
        student,
        out_dir=out_dir,
        input_keys=["question"],
        output_keys=["answer"],
        dspy_version="3.5.0",
        gepa_version="0.1.4",
    )
    valid_manifest = {
        "program": {"path": str(program_path), "sha256": sha256_file(program_path)},
        "gepa": {"state_artifact": artifact},
        "output_payload": optimizer_output_payload_inventory(out_dir),
    }
    manifest_path = out_dir / "manifest.json"

    # Drift source and omit/blank/corrupt program.sha256: verified mode must fail closed.
    program_path.write_text(clean_source + "# drift\n", encoding="utf-8")
    for bad_program_block in (
        {"path": str(program_path)},
        {"path": str(program_path), "sha256": ""},
        {"path": str(program_path), "sha256": "not-a-sha256"},
    ):
        bad_manifest = dict(valid_manifest, program=bad_program_block)
        manifest_path.write_text(
            json.dumps(bad_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        with pytest.raises(GEPAStateError, match="program.sha256"):
            load_gepa_program(out_dir)
        with pytest.raises(GEPAStateError, match="program.sha256"):
            load_gepa_program(out_dir, program_path=program_path)

    # Restore valid source + manifest and verify symlinked out_dir root is rejected.
    program_path.write_text(clean_source, encoding="utf-8")
    manifest_path.write_text(
        json.dumps(valid_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    alias = tmp_path / "opt-alias"
    alias.symlink_to(out_dir, target_is_directory=True)
    with pytest.raises(GEPAStateError, match="symlink"):
        load_gepa_state(alias)
    with pytest.raises(GEPAStateError, match="symlink"):
        load_gepa_program(alias)


def test_protected_snapshot_gepa_materializer_strips_single_module_base_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DSPX_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DSPX_PROVIDER", "stub")
    monkeypatch.setenv("MLFLOW_ENABLE", "0")
    intent = ProgramIntent(
        name="SnapshotSafeGepaProgram",
        objective="Classify support ticket urgency.",
        inputs=["ticket_text"],
        outputs=["urgency"],
        metric="exact_match",
        runtime={"generated_source_profile": "protected_snapshot"},
    )
    artifact = materialize_program_from_intent(intent, outdir=tmp_path / "base")
    base_root = Path(artifact.root_path)
    previous_sig = sys.modules.get("signature")
    previous_mod = sys.modules.get("module")
    try:
        sys.modules["signature"] = _load_py_module(
            "signature", base_root / "signature.py"
        )
        mod_mod = _load_py_module("module", base_root / "module.py")
        sys.modules["module"] = mod_mod
        student = mod_mod.build_student()
        student.predict.signature = student.predict.signature.with_instructions(
            "Return exactly high, medium, or low."
        )
        state = extract_gepa_state(
            student,
            input_keys=["ticket_text"],
            output_keys=["urgency"],
            dspy_version="3.5.0",
            gepa_version="0.1.4",
        )
        state_sha = hashlib.sha256(
            (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8")
        ).hexdigest()
        rendered = render_pickle_free_gepa_program_code(
            intent.model_dump(),
            state=state,
            state_sha256=state_sha,
            base_program_code=(base_root / "program.py").read_text(encoding="utf-8"),
            protected_snapshot=True,
        )
        validate_generated_program_snapshot_sources(
            {
                "program": rendered,
                "module": (base_root / "module.py").read_text(encoding="utf-8"),
                "signature": (base_root / "signature.py").read_text(encoding="utf-8"),
            }
        )
        snap_path = tmp_path / "snapshot_single.py"
        snap_path.write_text(rendered, encoding="utf-8")
        rebuilt = _load_py_module("snapshot_single", snap_path).build_program()
        assert (
            rebuilt.predict.signature.instructions
            == "Return exactly high, medium, or low."
        )
    finally:
        if previous_sig is None:
            sys.modules.pop("signature", None)
        else:
            sys.modules["signature"] = previous_sig
        if previous_mod is None:
            sys.modules.pop("module", None)
        else:
            sys.modules["module"] = previous_mod


def test_classify_gepa_materialization_state_and_nonprotected_scope_metadata() -> None:
    from dspx.services.optimize_gepa_materializer import (
        classify_gepa_materialization_state,
    )

    assert classify_gepa_materialization_state(
        state_present=False,
        behavior_status="failed",
        behavior_results_present=False,
    ) == {
        "materialization_mode": "artifact_only_missing_gepa_state",
        "executable": False,
        "state_present": False,
        "non_executable_reason": "missing_pickle_free_gepa_state",
    }
    assert classify_gepa_materialization_state(
        state_present=True,
        behavior_status="failed",
        behavior_results_present=False,
    ) == {
        "materialization_mode": "artifact_only_behavior_refresh_failed",
        "executable": False,
        "state_present": True,
        "non_executable_reason": "behavior_refresh_failed",
    }
    assert classify_gepa_materialization_state(
        state_present=True,
        behavior_status="passed",
        behavior_results_present=True,
    ) == {
        "materialization_mode": "executable_state",
        "executable": True,
        "state_present": True,
        "non_executable_reason": None,
    }

    intent = {
        "name": "TicketClassifier",
        "objective": "Classify tickets",
        "inputs": ["ticket_text"],
        "outputs": ["urgency"],
    }
    missing_code = render_pickle_free_gepa_program_code(
        intent, state=None, state_sha256=None, protected_snapshot=False
    )
    assert "'state_present': False" in missing_code
    assert "'materialization_mode': 'artifact_only_missing_gepa_state'" in missing_code
    assert "'state_schema_version': None" in missing_code
    with pytest.raises(ValueError, match="requires validated pickle-free GEPA state"):
        render_pickle_free_gepa_program_code(
            intent, state=None, state_sha256=None, protected_snapshot=True
        )
