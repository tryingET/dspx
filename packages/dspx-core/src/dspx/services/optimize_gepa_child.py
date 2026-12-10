# summary: "Isolated -B subprocess boundary for GEPA optimization so upstream progress monitors stay process-owned."
# read_when:
#   - "Changing GEPA optimizer process isolation, error serialization, MLflow warning forwarding, or child reaping."

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence, cast

from dspx.services.gepa_proposal_policy import GEPAProposalConfig

CHILD_MODULE = "dspx.services.optimize_gepa_child"
CHILD_REQUEST_SCHEMA = "dspx-gepa-optimize-child-request-v1"
CHILD_RESULT_SCHEMA = "dspx-gepa-optimize-child-result-v1"
CHILD_MAX_STDOUT_BYTES = 4 * 1024 * 1024
CHILD_MAX_STDIN_BYTES = 1024 * 1024
CHILD_MAX_ERROR_MESSAGE_CHARS = 4000
CHILD_MAX_MLFLOW_WARNINGS = 64
CHILD_EXIT_OK = 0
CHILD_EXIT_ERROR = 5

_REQUEST_KEYS = frozenset(
    {
        "schema_version",
        "program_path",
        "train_path",
        "out_dir",
        "input_keys",
        "output_keys",
        "val_path",
        "student_provider",
        "reflection_provider",
        "auto",
        "max_metric_calls",
        "max_full_evals",
        "metric",
        "output_weights",
        "seed",
        "nrows",
        "num_threads",
        "proposal_config",
    }
)
_PROPOSAL_CONFIG_KEYS = frozenset(
    {
        "sampling",
        "proposal_n",
        "proposal_p",
        "selection",
        "top_k",
        "acceptance",
    }
)
_OK_ENVELOPE_KEYS = frozenset(
    {"schema_version", "kind", "result", "mlflow_fluent_warnings"}
)
_ERROR_ENVELOPE_KEYS = frozenset(
    {"schema_version", "kind", "error", "mlflow_fluent_warnings"}
)
_MLFLOW_FLUENT_LOGGER = "mlflow.tracing.fluent"


class GEPAOptimizeChildOutputLimit(RuntimeError):
    """Child exceeded the bounded JSON result envelope budget."""


def default_child_argv() -> tuple[str, ...]:
    return (sys.executable, "-B", "-m", CHILD_MODULE)


def child_environment() -> dict[str, str]:
    """Build child env preserving caller config while preventing bytecode writes."""

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    package_root = str(Path(__file__).resolve().parents[2])
    existing = env.get("PYTHONPATH", "")
    parts = [part for part in existing.split(os.pathsep) if part] if existing else []
    if package_root not in parts:
        env["PYTHONPATH"] = os.pathsep.join([package_root, *parts])
    return env


def build_gepa_child_request(
    *,
    program_path: Path,
    train_path: Path,
    out_dir: Path,
    input_keys: list[str] | None,
    output_keys: list[str] | None,
    val_path: Path | None,
    student_provider: str | None,
    reflection_provider: str | None,
    auto: str | None,
    max_metric_calls: int | None,
    max_full_evals: int | None,
    metric: str,
    output_weights: dict[str, float] | None,
    seed: int,
    nrows: int | None,
    num_threads: int,
    proposal_config: GEPAProposalConfig,
) -> dict[str, Any]:
    return {
        "schema_version": CHILD_REQUEST_SCHEMA,
        "program_path": str(program_path),
        "train_path": str(train_path),
        "out_dir": str(out_dir),
        "input_keys": list(input_keys) if input_keys is not None else None,
        "output_keys": list(output_keys) if output_keys is not None else None,
        "val_path": str(val_path) if val_path is not None else None,
        "student_provider": student_provider,
        "reflection_provider": reflection_provider,
        "auto": auto,
        "max_metric_calls": max_metric_calls,
        "max_full_evals": max_full_evals,
        "metric": metric,
        "output_weights": (
            {str(k): float(v) for k, v in output_weights.items()}
            if output_weights is not None
            else None
        ),
        "seed": seed,
        "nrows": nrows,
        "num_threads": num_threads,
        "proposal_config": {
            "sampling": proposal_config.sampling,
            "proposal_n": proposal_config.proposal_n,
            "proposal_p": proposal_config.proposal_p,
            "selection": proposal_config.selection,
            "top_k": proposal_config.top_k,
            "acceptance": proposal_config.acceptance,
        },
    }


def _reap_child_process(process: subprocess.Popen[bytes]) -> None:
    """Terminate the child's session and reap the leader without spawning threads."""

    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        grace_deadline = time.monotonic() + 0.25
        while process.poll() is None and time.monotonic() < grace_deadline:
            time.sleep(0.01)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if process.stdin is not None:
        process.stdin.close()
    if process.stdout is not None:
        process.stdout.close()
    process.wait(timeout=5)


def _run_duplex_child(
    argv: Sequence[str],
    *,
    payload: bytes,
    env: Mapping[str, str],
    cwd: str,
    timeout: float | None,
    max_output: int,
) -> subprocess.CompletedProcess[bytes]:
    if timeout is not None and timeout <= 0:
        raise ValueError("child timeout must be > 0")
    if max_output < 0:
        raise ValueError("child max_output must be >= 0")
    process = subprocess.Popen(
        list(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=dict(env),
        cwd=cwd,
        close_fds=True,
        start_new_session=True,
    )
    assert process.stdin is not None and process.stdout is not None
    deadline = None if timeout is None else time.monotonic() + timeout
    output = bytearray()
    pending = memoryview(payload)
    try:
        with selectors.DefaultSelector() as selector:
            os.set_blocking(process.stdin.fileno(), False)
            os.set_blocking(process.stdout.fileno(), False)
            selector.register(process.stdout, selectors.EVENT_READ)
            if pending:
                selector.register(process.stdin, selectors.EVENT_WRITE)
            else:
                process.stdin.close()
            while selector.get_map():
                remaining: float | None = None
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(list(argv), timeout or 0.0)
                for key, _ in selector.select(remaining):
                    if key.fileobj is process.stdout:
                        chunk = os.read(
                            process.stdout.fileno(),
                            min(65536, max_output - len(output) + 1),
                        )
                        if not chunk:
                            selector.unregister(process.stdout)
                            process.stdout.close()
                        else:
                            if len(output) + len(chunk) > max_output:
                                raise GEPAOptimizeChildOutputLimit(
                                    "GEPA optimizer child stdout limit exceeded"
                                )
                            output.extend(chunk)
                    else:
                        try:
                            written = os.write(process.stdin.fileno(), pending[:65536])
                            pending = pending[written:]
                        except BrokenPipeError:
                            pending = memoryview(b"")
                        if not pending:
                            selector.unregister(process.stdin)
                            process.stdin.close()
            wait_timeout = (
                None if deadline is None else max(0.0, deadline - time.monotonic())
            )
            process.wait(timeout=wait_timeout)
        return subprocess.CompletedProcess(
            list(argv), process.returncode, bytes(output), b""
        )
    finally:
        _reap_child_process(process)


def _reemit_mlflow_warnings(warnings: object) -> None:
    if not isinstance(warnings, list):
        return
    logger = logging.getLogger(_MLFLOW_FLUENT_LOGGER)
    for item in warnings[:CHILD_MAX_MLFLOW_WARNINGS]:
        if isinstance(item, str) and item:
            logger.warning("%s", item)


def _reconstruct_child_error(error: Mapping[str, Any]) -> Exception:
    error_type = str(error.get("type") or "RuntimeError")
    message = str(error.get("message") or "GEPA optimizer child failed")

    if error_type == "ValueError":
        return ValueError(message)
    if error_type == "KeyError":
        return KeyError(message)
    if error_type == "FileNotFoundError":
        return FileNotFoundError(message)
    if error_type == "ProviderSelectionRequiredError":
        from dspx.provider_registry import ProviderSelectionRequiredError

        return ProviderSelectionRequiredError(message)
    if error_type == "UnsupportedProviderError":
        from dspx.provider_registry import UnsupportedProviderError

        return UnsupportedProviderError(message)
    if error_type == "UnknownProviderError":
        from dspx.provider_registry import UnknownProviderError

        return UnknownProviderError(message)
    if error_type == "PermissionError":
        return PermissionError(message)
    if error_type == "LMTransportError":
        from dspy import LMTransportError

        return LMTransportError(
            message,
            code=str(error.get("code") or "effect_indeterminate"),
            model=str(error.get("model") or "unknown"),
            provider=str(error.get("provider") or "unknown"),
        )
    if error_type == "LMUnsupportedFeatureError":
        from dspy import LMUnsupportedFeatureError

        return LMUnsupportedFeatureError(message)
    return RuntimeError(message)


def run_gepa_optimize_child(
    payload: Mapping[str, Any],
    *,
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Run one GEPA optimization in a fresh child process and return its result dict."""

    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > CHILD_MAX_STDIN_BYTES:
        raise ValueError("GEPA optimizer child request exceeds size limit")

    completed = _run_duplex_child(
        default_child_argv() if argv is None else argv,
        payload=encoded,
        env=child_environment() if env is None else env,
        cwd=os.getcwd() if cwd is None else cwd,
        timeout=timeout,
        max_output=CHILD_MAX_STDOUT_BYTES,
    )
    if completed.returncode not in {CHILD_EXIT_OK, CHILD_EXIT_ERROR}:
        raise RuntimeError(
            f"GEPA optimizer child exited abnormally with status {completed.returncode}"
        )
    try:
        envelope = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("GEPA optimizer child returned invalid JSON") from exc
    if not isinstance(envelope, dict):
        raise RuntimeError("GEPA optimizer child returned non-object envelope")
    if envelope.get("schema_version") != CHILD_RESULT_SCHEMA:
        raise RuntimeError("GEPA optimizer child envelope schema mismatch")

    _reemit_mlflow_warnings(envelope.get("mlflow_fluent_warnings"))

    kind = envelope.get("kind")
    if kind == "ok" and completed.returncode == CHILD_EXIT_OK:
        if set(envelope) != _OK_ENVELOPE_KEYS or not isinstance(
            envelope.get("result"), dict
        ):
            raise RuntimeError("GEPA optimizer child ok envelope shape drifted")
        return cast(dict[str, Any], envelope["result"])
    if kind == "error" and completed.returncode == CHILD_EXIT_ERROR:
        if set(envelope) != _ERROR_ENVELOPE_KEYS or not isinstance(
            envelope.get("error"), dict
        ):
            raise RuntimeError("GEPA optimizer child error envelope shape drifted")
        raise _reconstruct_child_error(cast(dict[str, Any], envelope["error"]))
    raise RuntimeError(
        f"GEPA optimizer child envelope kind {kind!r} mismatched exit status {completed.returncode}"
    )


# --- child entrypoint -------------------------------------------------------


class _BoundedWarningHandler(logging.Handler):
    def __init__(self, limit: int = CHILD_MAX_MLFLOW_WARNINGS) -> None:
        super().__init__(level=logging.WARNING)
        self.limit = limit
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if len(self.messages) < self.limit:
            self.messages.append(record.getMessage()[:CHILD_MAX_ERROR_MESSAGE_CHARS])


def _serialize_error(exc: Exception) -> dict[str, Any]:
    message = str(exc)
    if (
        isinstance(exc, KeyError)
        and len(exc.args) == 1
        and isinstance(exc.args[0], str)
    ):
        message = exc.args[0]
    payload: dict[str, Any] = {
        "type": type(exc).__name__,
        "message": message[:CHILD_MAX_ERROR_MESSAGE_CHARS],
    }
    for attr in ("code", "model", "provider"):
        value = getattr(exc, attr, None)
        if isinstance(value, str):
            payload[attr] = value[:256]
    return payload


def _decode_request(raw: bytes) -> dict[str, Any]:
    if len(raw) > CHILD_MAX_STDIN_BYTES:
        raise ValueError("GEPA optimizer child request exceeds size limit")
    payload = json.loads(raw.decode("utf-8"))
    if (
        not isinstance(payload, dict)
        or set(payload) != _REQUEST_KEYS
        or payload["schema_version"] != CHILD_REQUEST_SCHEMA
        or not isinstance(payload["proposal_config"], dict)
        or set(payload["proposal_config"]) != _PROPOSAL_CONFIG_KEYS
    ):
        raise ValueError("GEPA optimizer child request shape drifted")
    return cast(dict[str, Any], payload)


def _write_envelope(envelope_fd: int, envelope: Mapping[str, Any]) -> None:
    encoded = json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode("utf-8")
    view = memoryview(encoded)
    written = 0
    while written < len(view):
        written += os.write(envelope_fd, view[written:])


def main() -> int:
    envelope_fd = os.dup(1)
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull_fd, 1)
        os.dup2(devnull_fd, 2)
    finally:
        os.close(devnull_fd)

    warning_handler = _BoundedWarningHandler()
    fluent_logger = logging.getLogger(_MLFLOW_FLUENT_LOGGER)
    fluent_logger.addHandler(warning_handler)
    try:
        raw = sys.stdin.buffer.read(CHILD_MAX_STDIN_BYTES + 1)
        request = _decode_request(raw)

        from dspx.services.optimize_service import _run_gepa_optimize_in_process
        from dspx.tracing import enable_mlflow_from_env

        enable_mlflow_from_env()

        cfg_raw = cast(dict[str, Any], request["proposal_config"])
        proposal_config = GEPAProposalConfig(
            sampling=cfg_raw["sampling"],
            proposal_n=cfg_raw["proposal_n"],
            proposal_p=cfg_raw["proposal_p"],
            selection=cfg_raw["selection"],
            top_k=cfg_raw["top_k"],
            acceptance=cfg_raw["acceptance"],
        )
        result = _run_gepa_optimize_in_process(
            program_path=Path(str(request["program_path"])),
            train_path=Path(str(request["train_path"])),
            out_dir=Path(str(request["out_dir"])),
            input_keys=request["input_keys"],
            output_keys=request["output_keys"],
            val_path=(
                Path(str(request["val_path"]))
                if request["val_path"] is not None
                else None
            ),
            student_provider=request["student_provider"],
            reflection_provider=request["reflection_provider"],
            auto=request["auto"],
            max_metric_calls=request["max_metric_calls"],
            max_full_evals=request["max_full_evals"],
            metric=str(request["metric"]),
            output_weights=request["output_weights"],
            seed=int(request["seed"]),
            nrows=request["nrows"],
            num_threads=int(request["num_threads"]),
            proposal_config=proposal_config,
        )
        _write_envelope(
            envelope_fd,
            {
                "schema_version": CHILD_RESULT_SCHEMA,
                "kind": "ok",
                "mlflow_fluent_warnings": warning_handler.messages,
                "result": {
                    "out_dir": str(result.out_dir),
                    "input_keys": list(result.input_keys),
                    "output_keys": list(result.output_keys),
                    "chosen_output_keys": list(result.chosen_output_keys),
                    "metric": result.metric,
                    "output_weights": dict(result.output_weights),
                    "student_provider": result.student_provider,
                    "reflection_provider": result.reflection_provider,
                    "proposal_config": result.proposal_config,
                    "run_stats": result.run_stats,
                },
            },
        )
        return CHILD_EXIT_OK
    except Exception as exc:
        _write_envelope(
            envelope_fd,
            {
                "schema_version": CHILD_RESULT_SCHEMA,
                "kind": "error",
                "mlflow_fluent_warnings": warning_handler.messages,
                "error": _serialize_error(exc),
            },
        )
        return CHILD_EXIT_ERROR
    finally:
        fluent_logger.removeHandler(warning_handler)
        os.close(envelope_fd)


if __name__ == "__main__":
    raise SystemExit(main())
