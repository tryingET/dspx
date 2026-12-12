# summary: "Bounded streaming filesystem discovery for module synthesis evidence receipts."
# read_when:
#   - "Changing receipt tree traversal limits, newest-N selection, or incomplete-coverage reporting."

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import heapq
import os
from pathlib import Path
import stat
from typing import Any

DEFAULT_MAX_DISCOVERY_ENTRIES = 4_000
DEFAULT_MAX_DISCOVERY_DIRS = 512
DEFAULT_MAX_DISCOVERY_DEPTH = 16
_MAX_DISCOVERY_ERRORS = 64


@dataclass(frozen=True)
class ReceiptDiscoveryResult:
    paths: tuple[Path, ...]
    complete: bool
    truncated: bool
    truncation_reason: str | None
    entries_visited: int
    dirs_visited: int
    stats_performed: int
    candidates_seen: int
    max_heap_size: int
    errors: tuple[dict[str, Any], ...]


def _resolve_positive_limit(explicit: int | None, env_name: str, default: int) -> int:
    if explicit is not None and explicit > 0:
        return explicit
    raw = (os.getenv(env_name) or "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def resolve_receipt_discovery_limits(
    *,
    max_entries: int | None = None,
    max_dirs: int | None = None,
    max_depth: int | None = None,
) -> tuple[int, int, int]:
    prefix = "DSPX_MODULE_SYNTHESIS_EVIDENCE_MAX_DISCOVERY_"
    return (
        _resolve_positive_limit(
            max_entries, prefix + "ENTRIES", DEFAULT_MAX_DISCOVERY_ENTRIES
        ),
        _resolve_positive_limit(max_dirs, prefix + "DIRS", DEFAULT_MAX_DISCOVERY_DIRS),
        _resolve_positive_limit(
            max_depth, prefix + "DEPTH", DEFAULT_MAX_DISCOVERY_DEPTH
        ),
    )


def discover_bounded_receipts(
    scan_path: Path,
    *,
    max_receipts: int,
    max_entries: int | None = None,
    max_dirs: int | None = None,
    max_depth: int | None = None,
) -> ReceiptDiscoveryResult:
    entry_limit, dir_limit, depth_limit = resolve_receipt_discovery_limits(
        max_entries=max_entries,
        max_dirs=max_dirs,
        max_depth=max_depth,
    )
    if max_receipts <= 0:
        err = {
            "receipt_path": str(scan_path),
            "code": "receipt_discovery_incomplete",
            "stage": "discovery",
            "reason": "receipt_limit_nonpositive",
            "message": "receipt discovery limit must be positive",
            "entries_visited": 0,
            "max_entries": entry_limit,
            "dirs_visited": 0,
            "max_dirs": dir_limit,
            "max_depth": depth_limit,
            "candidates_seen": 0,
        }
        return ReceiptDiscoveryResult(
            paths=(),
            complete=False,
            truncated=True,
            truncation_reason="receipt_limit_nonpositive",
            entries_visited=0,
            dirs_visited=0,
            stats_performed=0,
            candidates_seen=0,
            max_heap_size=0,
            errors=(err,),
        )

    try:
        root_stat = os.stat(scan_path)
    except FileNotFoundError:
        return ReceiptDiscoveryResult(
            paths=(),
            complete=True,
            truncated=False,
            truncation_reason=None,
            entries_visited=0,
            dirs_visited=0,
            stats_performed=0,
            candidates_seen=0,
            max_heap_size=0,
            errors=(),
        )
    except OSError as exc:
        err = {
            "receipt_path": str(scan_path),
            "code": "receipt_discovery_error",
            "stage": "discovery",
            "message": str(exc),
            "error_type": exc.__class__.__name__,
        }
        return ReceiptDiscoveryResult(
            paths=(),
            complete=False,
            truncated=False,
            truncation_reason=None,
            entries_visited=0,
            dirs_visited=0,
            stats_performed=1,
            candidates_seen=0,
            max_heap_size=0,
            errors=(err,),
        )

    if stat.S_ISREG(root_stat.st_mode):
        matched = (scan_path,) if scan_path.name.endswith(".meta.json") else ()
        return ReceiptDiscoveryResult(
            paths=matched,
            complete=True,
            truncated=False,
            truncation_reason=None,
            entries_visited=1,
            dirs_visited=0,
            stats_performed=1,
            candidates_seen=len(matched),
            max_heap_size=len(matched),
            errors=(),
        )
    if not stat.S_ISDIR(root_stat.st_mode):
        return ReceiptDiscoveryResult(
            paths=(),
            complete=True,
            truncated=False,
            truncation_reason=None,
            entries_visited=0,
            dirs_visited=0,
            stats_performed=1,
            candidates_seen=0,
            max_heap_size=0,
            errors=(),
        )

    queue: deque[tuple[str, int]] = deque([(str(scan_path), 0)])
    heap: list[tuple[int, str]] = []
    errors: list[dict[str, Any]] = []
    error_count = 0
    dirs_visited = 0
    entries_visited = 0
    stats_performed = 1
    candidates_seen = 0
    max_heap_size = 0
    truncated = False
    truncation_reason: str | None = None

    def _record_error(target: str, exc: OSError) -> None:
        nonlocal error_count
        error_count += 1
        if len(errors) < _MAX_DISCOVERY_ERRORS:
            errors.append(
                {
                    "receipt_path": target,
                    "code": "receipt_discovery_error",
                    "stage": "discovery",
                    "message": str(exc),
                    "error_type": exc.__class__.__name__,
                }
            )

    def _mark_truncated(reason: str) -> None:
        nonlocal truncated, truncation_reason
        truncated = True
        if truncation_reason is None:
            truncation_reason = reason

    while queue:
        if dirs_visited >= dir_limit:
            _mark_truncated("dir_budget_exceeded")
            break
        current_dir, depth = queue.popleft()
        dirs_visited += 1
        entry_budget_hit = False
        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    if entries_visited >= entry_limit:
                        _mark_truncated("entry_budget_exceeded")
                        entry_budget_hit = True
                        break
                    entries_visited += 1
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError as exc:
                        _record_error(entry.path, exc)
                        continue
                    if is_dir:
                        if depth >= depth_limit:
                            _mark_truncated("depth_budget_exceeded")
                        elif dirs_visited + len(queue) >= dir_limit:
                            _mark_truncated("dir_budget_exceeded")
                        else:
                            queue.append((entry.path, depth + 1))
                        continue
                    if not entry.name.endswith(".meta.json"):
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                        stats_performed += 1
                    except OSError as exc:
                        _record_error(entry.path, exc)
                        continue
                    candidates_seen += 1
                    item = (mtime_ns, entry.path)
                    if len(heap) < max_receipts:
                        heapq.heappush(heap, item)
                        if len(heap) > max_heap_size:
                            max_heap_size = len(heap)
                    elif item > heap[0]:
                        heapq.heapreplace(heap, item)
        except OSError as exc:
            _record_error(current_dir, exc)
        if entry_budget_hit:
            break

    if truncated:
        errors.append(
            {
                "receipt_path": str(scan_path),
                "code": "receipt_discovery_incomplete",
                "stage": "discovery",
                "reason": truncation_reason,
                "message": (
                    f"receipt discovery stopped early ({truncation_reason}); "
                    "coverage is incomplete"
                ),
                "entries_visited": entries_visited,
                "max_entries": entry_limit,
                "dirs_visited": dirs_visited,
                "max_dirs": dir_limit,
                "max_depth": depth_limit,
                "candidates_seen": candidates_seen,
            }
        )

    complete = not truncated and error_count == 0
    if complete and candidates_seen <= max_receipts:
        selected = tuple(
            Path(path_str) for _, path_str in sorted(heap, key=lambda r: r[1])
        )
    else:
        selected = tuple(Path(path_str) for _, path_str in sorted(heap, reverse=True))

    return ReceiptDiscoveryResult(
        paths=selected,
        complete=complete,
        truncated=truncated,
        truncation_reason=truncation_reason,
        entries_visited=entries_visited,
        dirs_visited=dirs_visited,
        stats_performed=stats_performed,
        candidates_seen=candidates_seen,
        max_heap_size=max_heap_size,
        errors=tuple(errors),
    )
