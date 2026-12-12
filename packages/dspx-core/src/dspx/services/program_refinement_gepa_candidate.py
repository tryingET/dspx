# summary: "Materializes a local program candidate from validated GEPA optimizer output and refreshes candidate behavior evidence."
# read_when:
#   - "Changing GEPA candidate rendering, lineage, optimizer copying, manifest updates, or post-rewrite behavior refresh."
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Mapping

from dspx.cache import sha256_text
from dspx.services.optimize_gepa_materializer import (
    GEPA_PICKLE_FREE_RENDERER,
    classify_gepa_materialization_state,
    render_pickle_free_gepa_program_code,
)
from dspx.services.optimize_gepa_state import (
    GEPA_STATE_FILENAME,
    GEPA_STATE_SCHEMA_VERSION,
    GEPAStateError,
    assert_no_pickle_artifacts,
    load_gepa_state,
)
from dspx.services.program_intent import ProgramIntent
from dspx.services.program_refinement import load_program_manifest
from dspx.services.program_service import (
    _run_eval_behavior,
    materialize_program_from_intent,
)
from dspx.services.program_refinement_gepa_candidate_contracts import (
    PROGRAM_REFINEMENT_GEPA_CANDIDATE_RESULT_SCHEMA,
    ProgramRefinementGepaCandidateError,
    _candidate_root,
    _copy_optimizer_output,
    _identity_from_manifest,
    _json_text,
    _load_json_object,
    _load_ready_gepa_result,
    _preflight_paths,
    _safe_list,
    _safe_mapping,
    _sha256_file,
    _surface_path,
)
from dspx.services.program_refinement_gepa_metric_honesty import (
    METRIC_HONESTY_FIELD,
    MetricHonestyError,
    validate_metric_honesty_block,
)


def _render_gepa_program_code(
    intent: Mapping[str, Any],
    *,
    state: Mapping[str, Any] | None = None,
    state_sha256: str | None = None,
    base_program_code: str | None = None,
    protected_snapshot: bool = False,
) -> str:
    return render_pickle_free_gepa_program_code(
        intent,
        state=state,
        state_sha256=state_sha256,
        base_program_code=base_program_code,
        protected_snapshot=protected_snapshot,
    )


def _update_manifest_for_gepa_candidate(
    *,
    candidate_root: Path,
    source_manifest_path: Path,
    source_manifest_hash: str,
    source_identity: Mapping[str, str | None],
    gepa_result_path: Path,
    gepa_result_hash: str,
    optimizer_manifest_hash: str,
    optimizer_payload_inventory: Mapping[str, Any],
    metric_honesty: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    manifest_path = candidate_root / "manifest.json"
    manifest = _load_json_object(manifest_path, label="GEPA candidate manifest")
    intent = _safe_mapping(manifest.get("intent"))
    program_path = candidate_root / "program.py"
    if metric_honesty is not None and (
        _sha256_file(program_path) == metric_honesty["wrapper_program_sha256"]
    ):
        raise ProgramRefinementGepaCandidateError(
            "GEPA candidate program must be the source program, not the concept_coverage wrapper"
        )
    optimizer_dir = candidate_root / "gepa_optimizer_output"
    try:
        assert_no_pickle_artifacts(optimizer_dir)
    except GEPAStateError as exc:
        raise ProgramRefinementGepaCandidateError(str(exc)) from exc
    state_path = optimizer_dir / GEPA_STATE_FILENAME
    validated_state: dict[str, Any] | None = None
    state_sha256: str | None = None
    if state_path.exists():
        try:
            validated_state = load_gepa_state(optimizer_dir, verify_manifest=True)
        except GEPAStateError as exc:
            raise ProgramRefinementGepaCandidateError(str(exc)) from exc
        state_sha256 = _sha256_file(state_path)
    protected_snapshot = (
        _safe_mapping(intent.get("runtime")).get("generated_source_profile")
        == "protected_snapshot"
    )
    base_program_code = program_path.read_text(encoding="utf-8")
    program_path.write_text(
        _render_gepa_program_code(
            intent,
            state=validated_state,
            state_sha256=state_sha256,
            base_program_code=base_program_code,
            protected_snapshot=protected_snapshot,
        ),
        encoding="utf-8",
    )
    state_present = validated_state is not None
    state_ver = GEPA_STATE_SCHEMA_VERSION if state_present else None
    payload_tree = optimizer_payload_inventory.get("tree_hash")
    payload_count = len(optimizer_payload_inventory.get("files") or [])
    lineage_path = candidate_root / "gepa_candidate_lineage.json"
    lineage = {
        "schema_version": "program-gepa-candidate-lineage-v1",
        "source_identity": dict(source_identity),
        "source_manifest_path": str(source_manifest_path),
        "source_manifest_sha256": source_manifest_hash,
        "gepa_refinement_result_path": str(gepa_result_path),
        "gepa_refinement_result_sha256": gepa_result_hash,
        "gepa_optimizer_manifest_sha256": optimizer_manifest_hash,
        "gepa_optimizer_payload_tree_sha256": payload_tree,
        "gepa_optimizer_payload_file_count": payload_count,
        "pickle_free": True,
        "state_present": state_present,
        "gepa_state_schema_version": state_ver,
        "gepa_state_sha256": state_sha256,
        "authority": "local_gepa_candidate_lineage_only_non_authoritative",
        "non_authority": {
            "automatic_promotion": False,
            "winner_selection": False,
            "external_authority_export": False,
            "governance_authority": False,
            "external_mutation": False,
        },
    }
    if metric_honesty is not None:
        lineage[METRIC_HONESTY_FIELD] = dict(metric_honesty)
    lineage_path.write_text(_json_text(lineage), encoding="utf-8")

    candidate_assembly = _safe_mapping(manifest.get("candidate_assembly"))
    surfaces = [
        dict(item)
        for item in _safe_list(candidate_assembly.get("surfaces"))
        if isinstance(item, Mapping)
    ]
    surface_hashes = _safe_mapping(
        _safe_mapping(manifest.get("receipt_bundle")).get("evidence")
    ).get("surface_hashes")
    surface_hashes = dict(surface_hashes) if isinstance(surface_hashes, Mapping) else {}
    program_hash = _sha256_file(program_path)
    optimizer_manifest_rel = "gepa_optimizer_output/manifest.json"
    lineage_hash = _sha256_file(lineage_path)
    surface_hashes["program.py"] = program_hash
    surface_hashes[optimizer_manifest_rel] = optimizer_manifest_hash
    surface_hashes["gepa_candidate_lineage.json"] = lineage_hash
    for surface in surfaces:
        if surface.get("kind") == "program":
            surface["content_hash"] = program_hash
            surface["renderer"] = GEPA_PICKLE_FREE_RENDERER
    surfaces.extend(
        [
            {
                "kind": "gepa_optimizer_output",
                "path": optimizer_manifest_rel,
                "generator": "program-refine materialize-gepa-candidate",
                "content_hash": optimizer_manifest_hash,
                "schema_version": "dspy-gepa-optimizer-output-manifest",
            },
            {
                "kind": "gepa_candidate_lineage",
                "path": "gepa_candidate_lineage.json",
                "generator": "program-refine materialize-gepa-candidate",
                "content_hash": lineage_hash,
                "schema_version": "program-gepa-candidate-lineage-v1",
            },
        ]
    )
    surface_kinds = list(candidate_assembly.get("surface_kinds") or [])
    for kind in ["gepa_optimizer_output", "gepa_candidate_lineage"]:
        if kind not in surface_kinds:
            surface_kinds.append(kind)
    candidate_assembly["surface_kinds"] = surface_kinds
    candidate_assembly["surfaces"] = surfaces
    assembly_hash = sha256_text(
        _json_text(
            {
                "surface_kinds": surface_kinds,
                "surfaces": [
                    {
                        "kind": surface.get("kind"),
                        "path": surface.get("path"),
                        "content_hash": surface.get("content_hash"),
                    }
                    for surface in surfaces
                ],
            }
        )
    )
    candidate_assembly["content_hash"] = assembly_hash
    candidate_assembly["materialized_from"] = "gepa_optimizer_output"
    manifest["candidate_assembly"] = candidate_assembly
    manifest["gepa_refinement"] = {
        "schema_version": "program-gepa-candidate-materialization-v1",
        "status": "materialized_local_candidate",
        "source_identity": dict(source_identity),
        "source_manifest_path": str(source_manifest_path),
        "source_manifest_sha256": source_manifest_hash,
        "gepa_refinement_result_path": str(gepa_result_path),
        "gepa_refinement_result_sha256": gepa_result_hash,
        "gepa_optimizer_manifest_sha256": optimizer_manifest_hash,
        "gepa_optimizer_payload_tree_sha256": payload_tree,
        "gepa_optimizer_payload_file_count": payload_count,
        "pickle_free": True,
        "state_present": state_present,
        "gepa_state_schema_version": state_ver,
        "gepa_state_sha256": state_sha256,
        "non_authority": {
            "automatic_promotion": False,
            "winner_selection": False,
            "external_authority_export": False,
            "governance_authority": False,
            "external_mutation": False,
        },
    }
    if metric_honesty is not None:
        manifest["gepa_refinement"][METRIC_HONESTY_FIELD] = dict(metric_honesty)
    receipt_bundle = _safe_mapping(manifest.get("receipt_bundle"))
    evidence = _safe_mapping(receipt_bundle.get("evidence"))
    evidence.update(
        {
            "program_hash": program_hash,
            "assembly_hash": assembly_hash,
            "surface_hashes": surface_hashes,
            "gepa_optimizer_manifest_hash": optimizer_manifest_hash,
            "gepa_optimizer_manifest_path": optimizer_manifest_rel,
            "gepa_optimizer_payload_tree_hash": payload_tree,
            "gepa_optimizer_payload_file_count": payload_count,
            "gepa_candidate_lineage_hash": lineage_hash,
            "gepa_candidate_lineage_path": "gepa_candidate_lineage.json",
            "gepa_source_manifest_hash": source_manifest_hash,
            "gepa_refinement_result_hash": gepa_result_hash,
        }
    )
    receipt_bundle["evidence"] = evidence
    manifest["receipt_bundle"] = receipt_bundle
    manifest_path.write_text(_json_text(manifest), encoding="utf-8")
    manifest_hash = _sha256_file(manifest_path)
    meta_path = candidate_root / "manifest.json.meta.json"
    if meta_path.exists():
        try:
            meta_payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            meta_payload = {}
        if isinstance(meta_payload, dict):
            meta_payload["hash"] = manifest_hash
            meta_payload["output_hash"] = manifest_hash
            meta_path.write_text(_json_text(meta_payload), encoding="utf-8")
    return manifest


def _upsert_surface(
    surfaces: list[dict[str, Any]],
    *,
    kind: str,
    path: str,
    content_hash: str,
    schema_version: str,
    generator: str,
) -> None:
    entry = {
        "kind": kind,
        "path": path,
        "content_hash": content_hash,
        "schema_version": schema_version,
        "generator": generator,
    }
    for surface in surfaces:
        if surface.get("kind") == kind:
            surface.update(entry)
            return
    surfaces.append(entry)


def _remove_surface(surfaces: list[dict[str, Any]], *, kind: str, path: str) -> None:
    surfaces[:] = [
        surface
        for surface in surfaces
        if not (surface.get("kind") == kind or surface.get("path") == path)
    ]


def _source_summary_from_behavior_episode(
    behavior_episode_payload: Mapping[str, Any],
) -> dict[str, Any]:
    summary = _safe_mapping(behavior_episode_payload.get("summary"))
    return {
        "status": summary.get("status"),
        "source_count": summary.get("source_count"),
        "total": summary.get("total"),
        "passed": summary.get("passed"),
        "failed": summary.get("failed"),
        "error": summary.get("error"),
        "degraded": summary.get("degraded"),
        "status_counts": _safe_mapping(summary.get("status_counts")),
    }


def _refresh_gepa_candidate_behavior_evidence(candidate_root: Path) -> dict[str, Any]:
    """Refresh generated behavior evidence after the GEPA loader replaces program.py."""

    eval_behavior_path = candidate_root / "eval_behavior.py"
    if not eval_behavior_path.exists():
        return {
            "status": "not_applicable",
            "reason": "eval_behavior.py is absent",
            "behavior_episode_path": None,
            "behavior_episode_sha256": None,
            "behavior_results_path": None,
            "behavior_results_sha256": None,
            "oracle_evidence_removed": False,
        }

    behavior_episode_path = candidate_root / "behavior_episode.json"
    if behavior_episode_path.exists():
        behavior_episode_path.unlink()
    harness_result = _run_eval_behavior(candidate_root)
    if not behavior_episode_path.exists():
        raise ProgramRefinementGepaCandidateError(
            "GEPA candidate behavior refresh did not write behavior_episode.json"
        )
    behavior_episode_payload = _load_json_object(
        behavior_episode_path, label="GEPA candidate behavior episode"
    )
    behavior_episode_hash = _sha256_file(behavior_episode_path)
    behavior_results_path = candidate_root / "behavior_results.json"
    behavior_results_payload: dict[str, Any] | None = None
    behavior_results_hash: str | None = None
    if behavior_results_path.exists():
        behavior_results_payload = _load_json_object(
            behavior_results_path, label="GEPA candidate behavior results"
        )
        behavior_results_hash = _sha256_file(behavior_results_path)

    oracle_evidence_path = candidate_root / "oracle_evidence.json"
    oracle_evidence_removed = False
    if oracle_evidence_path.exists():
        oracle_evidence_path.unlink()
        oracle_evidence_removed = True

    manifest_path = candidate_root / "manifest.json"
    manifest = _load_json_object(manifest_path, label="GEPA candidate manifest")
    request = _safe_mapping(manifest.get("request"))
    request["behavior_episode_hash"] = behavior_episode_hash
    if behavior_results_hash is not None:
        request["behavior_results_hash"] = behavior_results_hash
    else:
        request["behavior_results_hash"] = None
    request["oracle_evidence_hash"] = None
    manifest["request"] = request

    receipt_bundle = _safe_mapping(manifest.get("receipt_bundle"))
    evidence = _safe_mapping(receipt_bundle.get("evidence"))
    surface_hashes = _safe_mapping(evidence.get("surface_hashes"))
    surface_hashes["behavior_episode.json"] = behavior_episode_hash
    evidence["behavior_episode_hash"] = behavior_episode_hash
    evidence["behavior_episode_path"] = "behavior_episode.json"
    if behavior_results_hash is not None:
        surface_hashes["behavior_results.json"] = behavior_results_hash
        evidence["behavior_results_hash"] = behavior_results_hash
        evidence["behavior_results_path"] = "behavior_results.json"
    else:
        surface_hashes.pop("behavior_results.json", None)
        evidence["behavior_results_hash"] = None
        evidence["behavior_results_path"] = None
    surface_hashes.pop("oracle_evidence.json", None)
    evidence["oracle_evidence_hash"] = None
    evidence["oracle_evidence_path"] = None
    evidence["surface_hashes"] = surface_hashes
    receipt_bundle["evidence"] = evidence
    manifest["receipt_bundle"] = receipt_bundle

    candidate_assembly = _safe_mapping(manifest.get("candidate_assembly"))
    surfaces = [
        dict(item)
        for item in _safe_list(candidate_assembly.get("surfaces"))
        if isinstance(item, Mapping)
    ]
    _upsert_surface(
        surfaces,
        kind="behavior_episode",
        path="behavior_episode.json",
        content_hash=behavior_episode_hash,
        schema_version="program-behavior-episode-v1",
        generator="program-refine materialize-gepa-candidate behavior-refresh",
    )
    if behavior_results_hash is not None:
        _upsert_surface(
            surfaces,
            kind="behavior_results",
            path="behavior_results.json",
            content_hash=behavior_results_hash,
            schema_version="program-behavior-results-v1",
            generator="program-refine materialize-gepa-candidate behavior-refresh",
        )
    else:
        _remove_surface(surfaces, kind="behavior_results", path="behavior_results.json")
    _remove_surface(surfaces, kind="oracle_evidence", path="oracle_evidence.json")
    surface_kinds = [
        str(kind)
        for kind in candidate_assembly.get("surface_kinds") or []
        if str(kind) not in {"oracle_evidence"}
    ]
    if "behavior_episode" not in surface_kinds:
        surface_kinds.append("behavior_episode")
    if behavior_results_hash is not None and "behavior_results" not in surface_kinds:
        surface_kinds.append("behavior_results")
    if behavior_results_hash is None:
        surface_kinds = [kind for kind in surface_kinds if kind != "behavior_results"]
    candidate_assembly["surface_kinds"] = surface_kinds
    candidate_assembly["surfaces"] = surfaces
    manifest["candidate_assembly"] = candidate_assembly

    episode_summary = _source_summary_from_behavior_episode(behavior_episode_payload)
    execution_episode = _safe_mapping(manifest.get("execution_episode"))
    execution_episode["behavior_status"] = episode_summary.get("status")
    execution_episode["behavior_evidence_summary"] = episode_summary
    execution_episode["behavior_orchestration"] = {
        "status": "passed",
        "harness": "eval_behavior.py",
        "returncode": harness_result.get("returncode"),
        "result_artifact": "behavior_episode.json",
        "result_hash": behavior_episode_hash,
        "summary": _safe_mapping(behavior_episode_payload.get("summary")),
    }
    execution_episode["oracle_evidence"] = None
    materialization = _safe_mapping(execution_episode.get("materialization"))
    generated_files = [
        str(path)
        for path in materialization.get("generated_files") or []
        if str(path) not in {"behavior_results.json", "oracle_evidence.json"}
    ]
    if (
        behavior_results_hash is not None
        and "behavior_results.json" not in generated_files
    ):
        generated_files.append("behavior_results.json")
    if "behavior_episode.json" not in generated_files:
        generated_files.append("behavior_episode.json")
    materialization["generated_files"] = sorted(generated_files)
    materialization["generated_file_count"] = len(generated_files)
    execution_episode["materialization"] = materialization
    if behavior_results_hash is not None and behavior_results_payload is not None:
        behavior_summary = _safe_mapping(behavior_results_payload.get("summary"))
        execution_episode["behavior_results"] = {
            "path": "behavior_results.json",
            "content_hash": behavior_results_hash,
            "summary": behavior_summary,
        }
        execution_episode["behavioral_evaluation"] = {
            "status": behavior_summary.get("status"),
            "result_artifact": "behavior_results.json",
            "result_hash": behavior_results_hash,
            "summary": behavior_summary,
        }
    else:
        execution_episode["behavior_results"] = None
        execution_episode["behavioral_evaluation"] = {
            "status": "missing_results",
            "result_artifact": None,
            "result_hash": None,
            "summary": {},
        }
    metadata = _safe_mapping(execution_episode.get("metadata"))
    metadata["behavior_episode"] = dict(behavior_episode_payload)
    if behavior_results_payload is not None:
        metadata["behavior_results"] = dict(behavior_results_payload)
    else:
        metadata.pop("behavior_results", None)
    metadata.pop("program_oracle_evidence", None)
    execution_episode["metadata"] = metadata
    manifest["execution_episode"] = execution_episode
    manifest["behavior_episode_artifact"] = {
        "path": "behavior_episode.json",
        "content_hash": behavior_episode_hash,
        "schema_version": "program-behavior-episode-v1",
    }
    manifest["oracle_evidence_artifact"] = None
    manifest["oracle_readability"] = {
        "status": "not_applicable_after_gepa_program_rewrite",
        "path": None,
        "content_hash": None,
        "summary": {},
        "facets": {},
        "reason": "program-refine materialize-gepa-candidate refreshed behavior evidence after replacing program.py; stale program-gen oracle_evidence.json was removed",
        "authority": "oracle_readability_only_non_authoritative",
    }

    gepa_refinement = _safe_mapping(manifest.get("gepa_refinement"))
    ep_status = str(episode_summary.get("status") or "failed")
    exec_ok = ep_status == "passed" and behavior_results_hash is not None
    readiness = classify_gepa_materialization_state(
        state_present=bool(gepa_refinement.get("gepa_state_sha256")),
        behavior_status=ep_status,
        behavior_results_present=behavior_results_hash is not None,
    )
    gepa_refinement.update(readiness)
    gepa_refinement["behavior_refresh"] = {
        "status": "refreshed",
        "behavior_status": ep_status,
        "execution_succeeded": exec_ok,
        "behavior_episode_sha256": behavior_episode_hash,
        "behavior_results_sha256": behavior_results_hash,
        "oracle_evidence_removed_as_stale": oracle_evidence_removed,
        "authority": "local_behavior_evidence_only_non_authoritative",
    }
    manifest["gepa_refinement"] = gepa_refinement
    manifest_path.write_text(_json_text(manifest), encoding="utf-8")
    manifest_hash = _sha256_file(manifest_path)
    meta_path = candidate_root / "manifest.json.meta.json"
    if meta_path.exists():
        meta_payload = _load_json_object(
            meta_path, label="GEPA candidate manifest meta"
        )
        run_summary = _safe_mapping(meta_payload.get("run_summary"))
        run_summary.update(
            {
                "behavior_episode_path": "behavior_episode.json",
                "behavior_episode_hash": behavior_episode_hash,
                "behavior_results_hash": behavior_results_hash,
                "behavior_summary": episode_summary,
                "oracle_evidence_hash": None,
                "generated_files": sorted(generated_files),
            }
        )
        replay_inputs = _safe_mapping(meta_payload.get("replay_inputs"))
        replay_inputs["intent"] = _safe_mapping(manifest.get("intent"))
        execution_replay = _safe_mapping(meta_payload.get("execution_replay"))
        output_identity = _safe_mapping(execution_replay.get("output_identity"))
        output_identity["algorithm"] = "sha256"
        output_identity["hash"] = manifest_hash
        execution_replay["output_identity"] = output_identity
        meta_payload.update(
            {
                "hash": manifest_hash,
                "output_hash": manifest_hash,
                "output_path": str(manifest_path),
                "cache_enabled": False,
                "replay_inputs": replay_inputs,
                "run_summary": run_summary,
                "execution_replay": execution_replay,
                "program_intent": _safe_mapping(manifest.get("intent")),
                "program_candidate_assembly": candidate_assembly,
                "program_execution_episode": execution_episode,
                "program_behavior_episode": behavior_episode_payload,
                "program_behavior_episode_artifact": _safe_mapping(
                    manifest.get("behavior_episode_artifact")
                ),
                "program_behavior_results": behavior_results_payload,
                "program_oracle_evidence": None,
                "program_oracle_readability": _safe_mapping(
                    manifest.get("oracle_readability")
                ),
                "program_receipt_bundle": receipt_bundle,
            }
        )
        meta_path.write_text(_json_text(meta_payload), encoding="utf-8")

    br_path = str(behavior_results_path) if behavior_results_hash is not None else None
    return {
        "status": "refreshed",
        "behavior_status": ep_status,
        "execution_succeeded": exec_ok,
        "behavior_episode_path": str(behavior_episode_path),
        "behavior_episode_sha256": behavior_episode_hash,
        "behavior_results_path": br_path,
        "behavior_results_sha256": behavior_results_hash,
        "summary": _safe_mapping(behavior_episode_payload.get("summary")),
        "oracle_evidence_removed": oracle_evidence_removed,
    }


def materialize_gepa_refinement_candidate(
    *,
    manifest_path: Path,
    gepa_result_path: Path,
    outdir: Path,
    result_out: Path | None = None,
) -> dict[str, Any]:
    """Materialize a local candidate assembly from hash-bound GEPA optimizer output."""

    manifest_path = manifest_path.expanduser().resolve()
    gepa_result_path = gepa_result_path.expanduser().resolve()
    outdir = outdir.expanduser().resolve()
    result_out = result_out.expanduser().resolve() if result_out is not None else None
    source_manifest = load_program_manifest(manifest_path)
    source_identity = _identity_from_manifest(source_manifest)
    source_root = _candidate_root(source_manifest, manifest_path)
    source_program = _surface_path(
        source_manifest, manifest_path, kind="program", default="program.py"
    )
    if not source_program.exists():
        raise ProgramRefinementGepaCandidateError(
            f"source program.py not found: {source_program}"
        )
    source_program_hash = _sha256_file(source_program)
    source_manifest_hash = _sha256_file(manifest_path)
    gepa_result, optimizer_manifest, optimizer_root = _load_ready_gepa_result(
        gepa_result_path,
        source_identity=source_identity,
        source_program_hash=source_program_hash,
        source_manifest=source_manifest,
        source_program_path=source_program,
    )
    metric_honesty: dict[str, str] | None = None
    if optimizer_manifest.get(METRIC_HONESTY_FIELD) is not None:
        try:
            metric_honesty = validate_metric_honesty_block(
                optimizer_manifest.get(METRIC_HONESTY_FIELD)
            )
        except MetricHonestyError as exc:
            raise ProgramRefinementGepaCandidateError(str(exc)) from exc
    _preflight_paths(
        source_root=source_root,
        optimizer_root=optimizer_root,
        outdir=outdir,
        result_out=result_out,
        gepa_result_path=gepa_result_path,
    )
    try:
        assert_no_pickle_artifacts(optimizer_root)
    except GEPAStateError as exc:
        raise ProgramRefinementGepaCandidateError(str(exc)) from exc
    if outdir.exists():
        raise ProgramRefinementGepaCandidateError(
            f"GEPA candidate output directory already exists: {outdir}"
        )
    source_intent = _safe_mapping(source_manifest.get("intent"))
    if not source_intent:
        raise ProgramRefinementGepaCandidateError("source manifest is missing intent")
    next_intent = dict(source_intent)
    constraints = [str(item) for item in next_intent.get("constraints") or []]
    marker = "load local GEPA optimizer output as the candidate program implementation"
    if marker not in constraints:
        constraints.append(marker)
    next_intent["constraints"] = constraints
    options = _safe_mapping(next_intent.get("options"))
    options["gepa_candidate_lineage"] = {
        "schema_version": "program-gepa-candidate-lineage-v1",
        "source_identity": dict(source_identity),
        "source_manifest_path": str(manifest_path),
        "gepa_refinement_result_path": str(gepa_result_path),
        "authority": "local_gepa_refinement_candidate_only_non_authoritative",
    }
    next_intent["options"] = options
    artifact_root: Path | None = None
    behavior_refresh: dict[str, Any] = {}
    try:
        artifact = materialize_program_from_intent(
            ProgramIntent.model_validate(next_intent),
            outdir=outdir,
            intent_source=(
                Path(
                    str(
                        _safe_mapping(source_manifest.get("request")).get(
                            "intent_source"
                        )
                    )
                )
                .expanduser()
                .resolve()
                if isinstance(
                    _safe_mapping(source_manifest.get("request")).get("intent_source"),
                    str,
                )
                and str(
                    _safe_mapping(source_manifest.get("request")).get("intent_source")
                ).strip()
                else None
            ),
        )
        artifact_root = Path(artifact.root_path)
        optimizer_destination = artifact_root / "gepa_optimizer_output"
        optimizer_manifest_hash = str(
            _safe_mapping(gepa_result.get("gepa_output")).get("manifest_sha256")
        )
        optimizer_payload_inventory = _copy_optimizer_output(
            optimizer_root,
            optimizer_destination,
            expected_manifest_hash=optimizer_manifest_hash,
        )
        updated_manifest = _update_manifest_for_gepa_candidate(
            candidate_root=artifact_root,
            source_manifest_path=manifest_path,
            source_manifest_hash=source_manifest_hash,
            source_identity=source_identity,
            gepa_result_path=gepa_result_path,
            gepa_result_hash=_sha256_file(gepa_result_path),
            optimizer_manifest_hash=optimizer_manifest_hash,
            optimizer_payload_inventory=optimizer_payload_inventory,
            metric_honesty=metric_honesty,
        )
        behavior_refresh = _refresh_gepa_candidate_behavior_evidence(artifact_root)
        updated_manifest = _load_json_object(
            artifact_root / "manifest.json", label="GEPA candidate manifest"
        )
    except Exception:
        if artifact_root is not None:
            shutil.rmtree(artifact_root, ignore_errors=True)
        raise
    candidate_manifest_path = artifact_root / "manifest.json"
    gepa_ref = _safe_mapping(updated_manifest.get("gepa_refinement"))
    gepa_out = _safe_mapping(gepa_result.get("gepa_output"))
    opt_prog = _safe_mapping(optimizer_manifest.get("program"))
    candidate_ident = _identity_from_manifest(updated_manifest)
    result = {
        "schema_version": PROGRAM_REFINEMENT_GEPA_CANDIDATE_RESULT_SCHEMA,
        "status": "materialized",
        "materialization_mode": gepa_ref.get("materialization_mode"),
        "executable": bool(gepa_ref.get("executable")),
        "non_executable_reason": gepa_ref.get("non_executable_reason"),
        "created_from": {
            "manifest_path": str(manifest_path),
            "gepa_refinement_result_path": str(gepa_result_path),
            "gepa_optimizer_output_root": str(optimizer_root),
        },
        "source_identity": dict(source_identity),
        "gepa_output": {
            "copied_to": str(artifact_root / "gepa_optimizer_output"),
            "manifest_sha256": str(gepa_out.get("manifest_sha256")),
            "payload_tree_sha256": optimizer_payload_inventory.get("tree_hash"),
            "payload_file_count": len(optimizer_payload_inventory.get("files") or []),
            "source_program_sha256": source_program_hash,
            "optimizer_manifest_program_sha256": str(opt_prog.get("sha256")),
            METRIC_HONESTY_FIELD: metric_honesty,
        },
        "behavior_refresh": behavior_refresh,
        "candidate": {
            "root_path": str(artifact_root),
            "manifest_path": str(candidate_manifest_path),
            "request_id": _safe_mapping(updated_manifest.get("request")).get(
                "request_id"
            ),
            "candidate_id": candidate_ident.get("candidate_id"),
            "assembly_id": candidate_ident.get("assembly_id"),
            "episode_id": candidate_ident.get("episode_id"),
            "receipt_bundle_id": candidate_ident.get("receipt_bundle_id"),
            "promotion_state": "not_promoted",
        },
        "effect": {
            "local_gepa_candidate_generated": True,
            "source_program_files_mutated": False,
            "source_dataset_artifacts_mutated": False,
            "gepa_optimizer_output_mutated": False,
            "external_authority_mutated": False,
            "governance_mutated": False,
        },
        "non_authority": {
            "local_candidate_generation_only": True,
            "automatic_promotion": False,
            "oracle_ranking": False,
            "oracle_pruning": False,
            "oracle_promotion": False,
            "winner_selection": False,
            "external_authority_export": False,
            "governance_authority": False,
            "external_mutation": False,
        },
        "notes": [
            "This command materializes one local candidate assembly from hash-bound GEPA optimizer output.",
            "It does not mutate the source candidate, GEPA output, AK, governance, Oracle authority, or external authority.",
            "It does not rank, select a winner, approve, promote, deploy, or activate the candidate.",
        ],
    }
    if result_out is not None:
        result_out.parent.mkdir(parents=True, exist_ok=True)
        result_out.write_text(_json_text(result), encoding="utf-8")
    return result
