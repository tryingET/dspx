# summary: "Zero-ambient sandbox factory and bounded image admission/cropping for DSPy 3.5 RLM."
# read_when:
#   - "Changing RLM config bounds, sandbox interpreter posture, or image admission/cropping."

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import io
from typing import Any, Literal

from dspx.image_admission import CEILINGS, ImageContractError, require
from dspx.services.program_rlm_history import (
    MAX_RLM_HISTORY_BYTES,
    RLM_HISTORY_SCHEMA_VERSION,
    RLM_HISTORY_SERIALIZATION,
    build_bounded_history_processor,
    load_rlm_history,
    save_rlm_history,
    write_private_json_atomic,
)

_MAX_ITERS = 32
_MAX_LLM_CALLS = 100
_MIN_OUTPUT_CHARS = 256
_MAX_OUTPUT_CHARS = 50_000
_MAX_HISTORY_MESSAGES = 256
_MAX_TOOL_CALLS = 512

SandboxPosture = Literal[
    "pyodide_wasm_zero_ambient",
    "custom_code_interpreter",
    "unsandboxed_local_subprocess_opt_in",
]

__all__ = [
    "MAX_RLM_HISTORY_BYTES",
    "RLMConfig",
    "RLMImageCommitment",
    "RLM_HISTORY_SCHEMA_VERSION",
    "RLM_HISTORY_SERIALIZATION",
    "SandboxPosture",
    "admit_rlm_image",
    "build_bounded_history_processor",
    "build_rlm_image_crop_tool",
    "build_zero_ambient_python_interpreter_factory",
    "crop_admitted_image",
    "load_rlm_history",
    "resolve_interpreter_factory",
    "save_rlm_history",
    "write_private_json_atomic",
]


def _require_bool(name: str, value: object) -> None:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")


def _require_int_range(name: str, value: object, low: int, high: int) -> None:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    if value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}")


@dataclass(frozen=True)
class RLMConfig:
    """Validated execution bounds and sandbox posture for DSPy 3.5 dspy.RLM."""

    max_iters: int = 10
    max_llm_calls: int = 20
    max_output_chars: int = 8_000
    allow_image_cropping: bool = False
    history_max_messages: int | None = None
    max_tool_calls: int = 64
    allow_unsandboxed_local_interpreter: bool = False

    def __post_init__(self) -> None:
        _require_int_range("max_iters", self.max_iters, 1, _MAX_ITERS)
        _require_int_range("max_llm_calls", self.max_llm_calls, 1, _MAX_LLM_CALLS)
        _require_int_range(
            "max_output_chars",
            self.max_output_chars,
            _MIN_OUTPUT_CHARS,
            _MAX_OUTPUT_CHARS,
        )
        _require_bool("allow_image_cropping", self.allow_image_cropping)
        if self.history_max_messages is not None:
            _require_int_range(
                "history_max_messages",
                self.history_max_messages,
                1,
                _MAX_HISTORY_MESSAGES,
            )
        _require_int_range("max_tool_calls", self.max_tool_calls, 1, _MAX_TOOL_CALLS)
        _require_bool(
            "allow_unsandboxed_local_interpreter",
            self.allow_unsandboxed_local_interpreter,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "max_iters": self.max_iters,
            "max_llm_calls": self.max_llm_calls,
            "max_output_chars": self.max_output_chars,
            "allow_image_cropping": self.allow_image_cropping,
            "history_max_messages": self.history_max_messages,
            "max_tool_calls": self.max_tool_calls,
            "allow_unsandboxed_local_interpreter": (
                self.allow_unsandboxed_local_interpreter
            ),
        }


@dataclass(frozen=True)
class RLMImageCommitment:
    """Receipt commitment for one admitted or cropped image (no raw pixel bytes)."""

    sha256: str
    width: int
    height: int
    mode: str
    format: str
    byte_length: int
    crop_box: tuple[int, int, int, int] | None = None
    source_sha256: str | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
            "mode": self.mode,
            "format": self.format,
            "byte_length": self.byte_length,
        }
        if self.crop_box is not None:
            payload["crop_box"] = list(self.crop_box)
        if self.source_sha256 is not None:
            payload["source_sha256"] = self.source_sha256
        return payload


def build_zero_ambient_python_interpreter_factory(
    *, allow_image_cropping: bool = False
) -> Callable[[], Any]:
    """Return a zero-ambient-effect Deno/Pyodide PythonInterpreter factory."""

    sandbox_packages: tuple[str, ...] = ("pillow",) if allow_image_cropping else ()

    def _factory() -> Any:
        from dspy.primitives.python_interpreter import PythonInterpreter

        return PythonInterpreter(
            enable_read_paths=[],
            enable_write_paths=[],
            enable_env_vars=[],
            enable_network_access=[],
            sync_files=False,
            sandbox_packages=sandbox_packages,
        )

    return _factory


def resolve_interpreter_factory(
    *,
    interpreter_factory: Callable[[], Any] | None,
    allow_image_cropping: bool,
    allow_unsandboxed_local_interpreter: bool,
) -> tuple[Callable[[], Any], SandboxPosture]:
    """Validate and wrap an interpreter factory, blocking unsandboxed LocalInterpreter by default."""

    from dspy.primitives.local_interpreter import LocalInterpreter

    if interpreter_factory is None:
        return (
            build_zero_ambient_python_interpreter_factory(
                allow_image_cropping=allow_image_cropping
            ),
            "pyodide_wasm_zero_ambient",
        )
    if not callable(interpreter_factory):
        raise ValueError("interpreter_factory must be callable")
    if interpreter_factory is LocalInterpreter or (
        isinstance(interpreter_factory, type)
        and issubclass(interpreter_factory, LocalInterpreter)
    ):
        if not allow_unsandboxed_local_interpreter:
            raise ValueError(
                "LocalInterpreter is not a security sandbox; pass "
                "allow_unsandboxed_local_interpreter=True only for explicit trusted-local opt-in"
            )
        return interpreter_factory, "unsandboxed_local_subprocess_opt_in"

    def _checked_factory() -> Any:
        instance = interpreter_factory()
        if isinstance(instance, LocalInterpreter):
            if not allow_unsandboxed_local_interpreter:
                shutdown = getattr(instance, "shutdown", None)
                if callable(shutdown):
                    shutdown()
                raise ValueError(
                    "LocalInterpreter is not a security sandbox; pass "
                    "allow_unsandboxed_local_interpreter=True only for explicit trusted-local opt-in"
                )
        return instance

    posture: SandboxPosture = (
        "unsandboxed_local_subprocess_opt_in"
        if allow_unsandboxed_local_interpreter
        else "custom_code_interpreter"
    )
    return _checked_factory, posture


def _encode_clean_png(pil_image: Any) -> tuple[Any, bytes]:
    from PIL import Image as PILImage

    width, height = pil_image.size
    require(width > 0 and height > 0, "image_input_invalid")
    require(
        width <= CEILINGS["max_width"]
        and height <= CEILINGS["max_height"]
        and width * height <= CEILINGS["max_pixels"],
        "image_budget",
    )
    normalized = (
        pil_image.convert("RGBA")
        if pil_image.mode in {"RGBA", "LA", "PA"}
        else pil_image.convert("RGB")
    )
    stripped = PILImage.frombytes(
        normalized.mode, normalized.size, normalized.tobytes()
    )
    buf = io.BytesIO()
    stripped.save(buf, format="PNG")
    raw = buf.getvalue()
    require(len(raw) <= CEILINGS["max_image_bytes"], "image_budget")
    return stripped, raw


def admit_rlm_image(value: Any) -> tuple[Any, RLMImageCommitment]:
    """Admit a dspy.Image (data: URI only), PIL Image, or raw bytes under DSPx ceilings."""

    import base64
    import dspy
    from PIL import Image as PILImage

    raw_bytes: bytes
    if isinstance(value, dspy.Image):
        url = str(getattr(value, "url", "") or "")
        if not url.startswith("data:image/"):
            raise ImageContractError("image_privacy")
        comma = url.find(",")
        if comma < 0 or ";base64" not in url[:comma]:
            raise ImageContractError("image_input_invalid")
        try:
            raw_bytes = base64.b64decode(url[comma + 1 :], validate=True)
        except Exception as exc:
            raise ImageContractError("image_input_invalid") from exc
        require(len(raw_bytes) <= CEILINGS["max_image_bytes"], "image_budget")
        with PILImage.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            stripped, clean_bytes = _encode_clean_png(opened)
    elif isinstance(value, PILImage.Image):
        stripped, clean_bytes = _encode_clean_png(value)
    elif isinstance(value, (bytes, bytearray)):
        raw_bytes = bytes(value)
        require(len(raw_bytes) <= CEILINGS["max_image_bytes"], "image_budget")
        with PILImage.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            stripped, clean_bytes = _encode_clean_png(opened)
    else:
        raise ImageContractError("image_input_invalid")

    admitted_img = dspy.Image(clean_bytes)
    commitment = RLMImageCommitment(
        sha256=hashlib.sha256(clean_bytes).hexdigest(),
        width=stripped.size[0],
        height=stripped.size[1],
        mode=stripped.mode,
        format="PNG",
        byte_length=len(clean_bytes),
    )
    return admitted_img, commitment


def crop_admitted_image(
    image: Any,
    *,
    left: int,
    top: int,
    right: int,
    bottom: int,
) -> tuple[Any, RLMImageCommitment]:
    """Crop an admitted image using strictly validated pixel bounds and stripped metadata."""

    import dspy

    for coord_name, coord in (
        ("left", left),
        ("top", top),
        ("right", right),
        ("bottom", bottom),
    ):
        if type(coord) is not int:
            raise ValueError(f"crop coordinate {coord_name} must be an integer")

    admitted, source_commitment = admit_rlm_image(image)
    pil_img = admitted.to_pil()
    width, height = pil_img.size
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise ValueError(
            f"crop box ({left}, {top}, {right}, {bottom}) out of bounds for {width}x{height} image"
        )
    cropped_pil = pil_img.crop((left, top, right, bottom))
    stripped, clean_bytes = _encode_clean_png(cropped_pil)
    cropped_img = dspy.Image(clean_bytes)
    commitment = RLMImageCommitment(
        sha256=hashlib.sha256(clean_bytes).hexdigest(),
        width=stripped.size[0],
        height=stripped.size[1],
        mode=stripped.mode,
        format="PNG",
        byte_length=len(clean_bytes),
        crop_box=(left, top, right, bottom),
        source_sha256=source_commitment.sha256,
    )
    return cropped_img, commitment


def build_rlm_image_crop_tool(
    admitted_images: Sequence[Any],
    *,
    recorded_crops: list[dict[str, object]],
    max_crops: int = 16,
) -> Any:
    """Build a bounded pure dspy.Tool cropping only admitted in-memory images by index."""

    import dspy

    images = list(admitted_images)

    def crop_image(
        image_index: int, left: int, top: int, right: int, bottom: int
    ) -> Any:
        if len(recorded_crops) >= max_crops:
            raise RuntimeError(f"image crop budget exceeded ({max_crops})")
        if type(image_index) is not int or not (0 <= image_index < len(images)):
            raise ValueError(f"image_index {image_index!r} out of range")
        cropped, commitment = crop_admitted_image(
            images[image_index], left=left, top=top, right=right, bottom=bottom
        )
        recorded_crops.append(commitment.to_dict())
        return cropped

    return dspy.Tool(
        crop_image,
        name="crop_image",
        desc=(
            "Crop an admitted input image by 0-based index using integer pixel bounds "
            "(left, top, right, bottom)."
        ),
    )
