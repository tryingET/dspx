# summary: "Enforces strict AST snapshot-source safety, candidate surface integrity, and no-follow private file I/O."
# read_when:
#   - "Changing protected generated-program snapshot safety, candidate surface hash checks, or private file publishing."

from __future__ import annotations

import ast
import hashlib
import os
import secrets
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dspx.security import confine_path
from dspx.services.run_replay_service import check_run_receipt

_MAX_STAGE_BYTES = 32 * 1024 * 1024

PROTECTED_BUILTIN_CALLS = {
    "Exception",
    "RuntimeError",
    "TypeError",
    "ValueError",
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "float",
    "int",
    "isinstance",
    "len",
    "list",
    "max",
    "min",
    "range",
    "set",
    "sorted",
    "str",
    "sum",
    "super",
    "tuple",
    "zip",
}

PROTECTED_MODULE_ATTRIBUTES = {
    "dspy": {
        "ChainOfThought",
        "Example",
        "History",
        "InputField",
        "Module",
        "OutputField",
        "Predict",
        "Prediction",
        "ReAct",
        "Reasoning",
        "Signature",
    },
    "dspx.tracing": set(),
    "hashlib": {"sha256"},
    "json": {"dumps", "loads"},
    "os": {"getenv"},
    "pathlib": {"Path"},
    "typing": {
        "Any",
        "Callable",
        "ClassVar",
        "Iterable",
        "Literal",
        "Mapping",
        "Optional",
        "Protocol",
        "Sequence",
        "TypeAlias",
        "TypeVar",
        "cast",
    },
}

PROTECTED_DENIED_ATTRIBUTES = set(
    "LM __builtins__ __call__ __class__ __code__ __delattr__ __dict__ "
    "__getattribute__ __getstate__ __globals__ __reduce__ __reduce_ex__ __setattr__ "
    "__setstate__ __subclasses__ __traceback__ ag_frame call configure context "
    "cr_frame dump_state environ f_builtins f_globals f_locals from_file from_url "
    "getoutput getstatusoutput gi_frame glob iterdir load load_state modules parse_file "
    "parse_raw read_bytes read_text rglob save setpriority settings setxattr sys tb_frame".split()
)


class ProgramCustodyError(RuntimeError):
    """Raised when a candidate file or private runtime write fails custody checks."""


def protected_declared_call_names(tree: ast.AST) -> set[str]:
    names = set(PROTECTED_BUILTIN_CALLS)
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(
                alias.asname or alias.name.split(".", 1)[0] for alias in node.names
            )
    return names


def stable_source_bytes(path: Path, *, expected_sha256: str | None = None) -> bytes:
    """Read a bounded regular non-symlink file and verify inode stability across read."""

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ProgramCustodyError("candidate source file is unavailable") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_STAGE_BYTES:
            raise ProgramCustodyError("candidate source file is invalid")
        raw = bytearray()
        while len(raw) <= _MAX_STAGE_BYTES:
            chunk = os.read(fd, min(65536, _MAX_STAGE_BYTES + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ) or len(raw) != before.st_size:
        raise ProgramCustodyError("candidate source changed while read")
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ProgramCustodyError("candidate source hash drifted")
    return bytes(raw)


def write_private_bytes_exclusive(path: Path, content: bytes) -> None:
    """Publish one private file without following or replacing an existing destination."""

    descriptor_parts = path.parent.parts
    if (
        len(descriptor_parts) == 5
        and descriptor_parts[:4] == ("/", "proc", "self", "fd")
        and descriptor_parts[4].isdigit()
    ):
        parent_fd = os.dup(int(descriptor_parts[4]))
        parent_info = os.fstat(parent_fd)
        if (
            not stat.S_ISDIR(parent_info.st_mode)
            or parent_info.st_uid != os.geteuid()
            or stat.S_IMODE(parent_info.st_mode) != 0o700
        ):
            os.close(parent_fd)
            raise ProgramCustodyError("descriptor-bound output directory is invalid")
    else:
        flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
        parent_fd = os.open(path.parent, flags)
    temporary_name = f".{path.name}.{secrets.token_hex(12)}.tmp"
    descriptor = -1
    published = False
    try:
        descriptor = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=parent_fd,
        )
        written = 0
        while written < len(content):
            count = os.write(descriptor, content[written:])
            if count <= 0:
                raise OSError("private runtime write made no progress")
            written += count
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.link(
            temporary_name,
            path.name,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
            follow_symlinks=False,
        )
        published = True
        os.unlink(temporary_name, dir_fd=parent_fd)
        os.fsync(parent_fd)
    except Exception:
        if published:
            try:
                os.unlink(path.name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
        raise
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary_name, dir_fd=parent_fd)
        except FileNotFoundError:
            pass
        os.close(parent_fd)


def verified_surface_declarations(
    manifest: Mapping[str, Any],
) -> list[dict[str, str]]:
    candidate = manifest.get("candidate_assembly")
    surfaces = candidate.get("surfaces") if isinstance(candidate, Mapping) else None
    declarations: list[dict[str, str]] = []
    if not isinstance(surfaces, list):
        return declarations
    for item in surfaces:
        if not isinstance(item, Mapping):
            continue
        path_text = str(item.get("path") or "").strip()
        content_hash = str(item.get("content_hash") or "").strip()
        if path_text and content_hash:
            declarations.append(
                {
                    "kind": str(item.get("kind") or path_text),
                    "path": path_text,
                    "content_hash": content_hash,
                }
            )
    return declarations


def verify_candidate_integrity(
    manifest_path: Path, manifest: Mapping[str, Any]
) -> None:
    candidate_root = manifest_path.parent.resolve()
    receipt_path = manifest_path.with_name(f"{manifest_path.name}.meta.json")
    replay = check_run_receipt(receipt_path)
    if replay.get("status") != "ok":
        raw_errors = replay.get("errors")
        errors: list[Any] = raw_errors if isinstance(raw_errors, list) else []
        detail = "; ".join(str(item) for item in errors[:3]) or str(
            replay.get("status")
        )
        raise ValueError(f"program candidate integrity check failed: {detail}")
    declarations = verified_surface_declarations(manifest)
    if not declarations:
        raise ValueError("program candidate manifest declares no hashable surfaces")
    for declaration in declarations:
        rel_path = declaration["path"]
        if rel_path == manifest_path.name:
            continue
        artifact_path = confine_path(candidate_root, rel_path)
        if not artifact_path.is_file():
            raise ValueError(f"program candidate artifact missing: {rel_path}")
        actual_hash = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
        expected_hash = declaration["content_hash"]
        if actual_hash != expected_hash:
            raise ValueError(
                "program candidate artifact hash mismatch for "
                f"{rel_path}: expected={expected_hash} actual={actual_hash}"
            )


def _validate_snapshot_sources(sources: Mapping[str, str]) -> None:
    from dspx.services.program_runtime_episode import (
        _DENIED_GENERATED_PROGRAM_ALIAS_CALLS,
        _DENIED_GENERATED_PROGRAM_CALLS,
        _DENIED_GENERATED_PROGRAM_METHODS,
        _GENERATED_SURFACE_TOP_LEVEL_NODES,
        _generated_surface_static_violations,
        _surface_import_roots,
    )

    violations: list[str] = []
    surface_exports: dict[str, set[str]] = {}
    for module_name, source in sources.items():
        try:
            tree = ast.parse(source, filename=f"{module_name}.py")
        except SyntaxError:
            continue
        exported: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                exported.add(node.name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                exported.update(
                    target.id for target in targets if isinstance(target, ast.Name)
                )
        surface_exports[module_name] = exported

    for filename, allowed_nodes in _GENERATED_SURFACE_TOP_LEVEL_NODES.items():
        module_name = filename.removesuffix(".py")
        source = sources.get(module_name)
        if source is None:
            if filename == "program.py":
                violations.append("program.py is missing")
            continue
        for root in _surface_import_roots(source) & {"module", "signature"}:
            if root not in sources:
                violations.append(
                    f"{filename} imports generated sibling {root}, but {root}.py is missing"
                )
        violations.extend(
            _generated_surface_static_violations(
                source,
                filename=filename,
                allowed_top_level_nodes=allowed_nodes,
            )
        )
        tree = ast.parse(source, filename=filename)
        os_aliases = {
            alias.asname or "os"
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "os"
        }
        module_targets = {
            alias.asname or alias.name.split(".", 1)[0]: alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        declared_call_names = protected_declared_call_names(tree)
        for node in ast.walk(tree):
            attribute_root: ast.AST | None = None
            attribute_depth = 0
            if isinstance(node, ast.Attribute):
                attribute_root = node.value
                attribute_depth = 1
                while isinstance(attribute_root, ast.Attribute):
                    attribute_depth += 1
                    attribute_root = attribute_root.value
            chained_module_attribute = (
                attribute_depth > 1
                and isinstance(attribute_root, ast.Name)
                and attribute_root.id in module_targets
            )
            direct_module_attribute_denied = False
            if (
                attribute_depth == 1
                and isinstance(attribute_root, ast.Name)
                and attribute_root.id in module_targets
                and isinstance(node, ast.Attribute)
            ):
                target_module = module_targets[attribute_root.id]
                allowed_attributes = PROTECTED_MODULE_ATTRIBUTES.get(
                    target_module, surface_exports.get(target_module)
                )
                direct_module_attribute_denied = (
                    allowed_attributes is None or node.attr not in allowed_attributes
                )
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "os"
                and any(alias.name != "getenv" for alias in node.names)
            ):
                violations.append(
                    f"{filename} line {node.lineno}: denied os import alias"
                )
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                allowed_imports = PROTECTED_MODULE_ATTRIBUTES.get(
                    node.module, surface_exports.get(node.module)
                )
                if allowed_imports is not None and any(
                    alias.name == "*" or alias.name not in allowed_imports
                    for alias in node.names
                ):
                    violations.append(
                        f"{filename} line {node.lineno}: module import is not allowed"
                    )
            if (
                isinstance(node, ast.ImportFrom)
                and node.module in {"dspy", "typing"}
                and any(
                    alias.name.startswith("_")
                    or alias.name in {"LM", "configure", "context", "settings", "sys"}
                    for alias in node.names
                )
            ):
                violations.append(
                    f"{filename} line {node.lineno}: denied module capability import"
                )
            if isinstance(node, ast.Attribute) and (
                node.attr
                in _DENIED_GENERATED_PROGRAM_METHODS | PROTECTED_DENIED_ATTRIBUTES
                or chained_module_attribute
                or direct_module_attribute_denied
                or node.attr.startswith("co_")
                or (
                    isinstance(node.value, ast.Name)
                    and node.value.id in os_aliases
                    and node.attr != "getenv"
                )
            ):
                violations.append(
                    f"{filename} line {node.lineno}: dangerous attribute capability is denied"
                )
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Store)
                and node.id in declared_call_names
            ):
                violations.append(
                    f"{filename} line {node.lineno}: callable binding cannot be replaced"
                )
            rebound_name: str | None = None
            if isinstance(node, ast.arg):
                rebound_name = node.arg
            elif isinstance(node, ast.ExceptHandler):
                rebound_name = node.name
            elif isinstance(node, (ast.MatchAs, ast.MatchStar)):
                rebound_name = node.name
            if rebound_name in declared_call_names:
                violations.append(
                    f"{filename} line {getattr(node, 'lineno', '?')}: "
                    "callable parameter cannot shadow"
                )
            if isinstance(node, ast.Name) and node.id in (
                _DENIED_GENERATED_PROGRAM_CALLS
                | _DENIED_GENERATED_PROGRAM_ALIAS_CALLS
                | {
                    "__builtins__",
                    "breakpoint",
                    "builtins",
                    "delattr",
                    "exit",
                    "help",
                    "input",
                    "quit",
                    "subprocess",
                    "sys",
                    "type",
                }
            ):
                violations.append(
                    f"{filename} line {node.lineno}: dangerous callable capability is denied"
                )
            if isinstance(node, ast.Call) and (
                isinstance(node.func, ast.Subscript)
                or (isinstance(node.func, ast.Name) and node.func.id == "getattr")
            ):
                violations.append(
                    f"{filename} line {node.lineno}: dynamic call target is denied"
                )
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id not in declared_call_names
            ):
                violations.append(
                    f"{filename} line {node.lineno}: undeclared callable is denied"
                )
    if set(sources) - {"program", "module", "signature"}:
        violations.append("snapshot exposes an unexpected generated module")
    if violations:
        raise ValueError(
            "generated program snapshot safety policy failed: "
            + "; ".join(violations[:5])
        )
