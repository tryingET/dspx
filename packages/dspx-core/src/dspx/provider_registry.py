# summary: "Exposes the explicit stub and loopback-HTTP typed provider support matrix."
# read_when:
#   - "Changing supported providers, provider selection, or replay-fixture construction."

from __future__ import annotations

import json
import os
import re
from typing import Final, Never

from .capabilities import ProviderCapabilities
from .dspy_typed_lm import DSPyTypedLMAdapter
from .openai_compatible_provider import OpenAICompatibleProvider
from .policy import check_provider_allowed
from .stub_provider import StubProvider

SUPPORTED_PROVIDER_NAMES: Final = ("stub", "openai-compatible")
REMOVED_PROVIDER_NAMES: Final = frozenset(
    {
        "claude-cli",
        "codex-exec",
        "dspy-lm-auth",
        "gemini-cli",
        "multi",
        "openrouter",
        "pi-rpc",
        "vllm-local",
    }
)
_PROVIDER_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_REPLAY_FIXTURE_ENV: Final = "DSPX_REPLAY_FIXTURE_JSON"
_INVALID_FIXTURE: Final = object()
_STUB_MODEL: Final = "stub/echo"
SOMA_DEFAULT_BASE_URL: Final = "http://127.0.0.1:1200/v1"
SOMA_DEFAULT_MODEL: Final = "baseline-text"

_STUB_CAPABILITIES: Final = ProviderCapabilities(
    code_exec=False,
    supports_tools=True,
    json_mode=False,
    multi_turn=True,
    structured_output_format="xml",
    supports_vision=False,
    supports_audio=False,
    supports_documents=False,
    supports_reasoning=False,
)
_OPENAI_COMPAT_CAPABILITIES: Final = ProviderCapabilities(
    code_exec=False,
    supports_tools=True,
    json_mode=False,
    multi_turn=True,
    structured_output_format="xml",
    supports_vision=True,
    supports_audio=True,
    supports_documents=True,
    supports_reasoning=False,
)


class ProviderSelectionRequiredError(RuntimeError):
    """Raised when a caller did not explicitly select a supported provider."""


class UnsupportedProviderError(RuntimeError):
    """Raised for a provider deliberately removed by the typed hard cutover."""


class UnknownProviderError(RuntimeError):
    """Raised for a name outside both supported and removed provider sets."""


def supported_provider_names() -> tuple[str, ...]:
    return SUPPORTED_PROVIDER_NAMES


def create(
    name: str = "stub",
    *,
    model: str | None = None,
    base_url: str | None = None,
    timeout: float = 30.0,
    enable_tools: bool = True,
    enable_reasoning: bool = False,
    enable_multimodal: bool | None = None,
) -> DSPyTypedLMAdapter:
    """Create one compiled-in provider; arbitrary registration is unsupported."""

    normalized = _validated_name(name)
    check_provider_allowed(normalized)
    if normalized == "stub":
        selected_model = _STUB_MODEL if model is None else model
        if selected_model != _STUB_MODEL:
            raise ValueError(f"stub provider model must be {_STUB_MODEL!r}")
        if base_url is not None or timeout != 30.0:
            raise ValueError("stub provider does not accept HTTP configuration")
        return DSPyTypedLMAdapter(
            StubProvider(model=_STUB_MODEL, supports_reasoning=enable_reasoning),
            cache=False,
            enable_tools=enable_tools,
            enable_reasoning=enable_reasoning,
            enable_multimodal=enable_multimodal,
        )
    if normalized == "openai-compatible":
        if model is None or base_url is None:
            raise ValueError("openai-compatible requires explicit model and base_url")
        return DSPyTypedLMAdapter(
            OpenAICompatibleProvider(
                base_url=base_url,
                model=model,
                timeout=timeout,
                supports_reasoning=enable_reasoning,
            ),
            cache=False,
            enable_tools=enable_tools,
            enable_reasoning=enable_reasoning,
            enable_multimodal=enable_multimodal,
        )
    _raise_unsupported_or_unknown(normalized)


def create_soma(
    *,
    model: str | None = None,
    base_url: str | None = None,
    timeout: float = 30.0,
    enable_tools: bool = True,
    enable_reasoning: bool = False,
    enable_multimodal: bool | None = None,
) -> DSPyTypedLMAdapter:
    """Create the standard workstation Soma loopback OpenAI-compatible provider."""

    return create(
        "openai-compatible",
        model=SOMA_DEFAULT_MODEL if model is None else model,
        base_url=SOMA_DEFAULT_BASE_URL if base_url is None else base_url,
        timeout=timeout,
        enable_tools=enable_tools,
        enable_reasoning=enable_reasoning,
        enable_multimodal=enable_multimodal,
    )


def create_configured(
    name: str,
    *,
    model: str | None = None,
    base_url: str | None = None,
    timeout: float | None = None,
    enable_tools: bool = True,
    enable_reasoning: bool | None = None,
    enable_multimodal: bool | None = None,
) -> DSPyTypedLMAdapter:
    """Create an explicitly named provider from canonical secret-free configuration."""

    normalized = _validated_name(name)
    check_provider_allowed(normalized)
    reasoning_enabled = (
        os.getenv("DSPX_ENABLE_REASONING", "").strip().lower() in {"1", "true", "yes"}
        if enable_reasoning is None
        else bool(enable_reasoning)
    )
    if normalized == "stub":
        if model is not None or base_url is not None or timeout is not None:
            raise ValueError("stub provider does not accept HTTP configuration")
        return create(
            "stub",
            enable_tools=enable_tools,
            enable_reasoning=reasoning_enabled,
            enable_multimodal=enable_multimodal,
        )
    if normalized != "openai-compatible":
        _raise_unsupported_or_unknown(normalized)
    if os.getenv("DSPX_OPENAI_COMPAT_API_KEY") is not None:
        raise ValueError("openai-compatible credentials are unsupported")
    selected_model = os.getenv("DSPX_OPENAI_COMPAT_MODEL") if model is None else model
    selected_base_url = (
        os.getenv("DSPX_OPENAI_COMPAT_API_BASE") if base_url is None else base_url
    )
    selected_timeout = timeout
    if selected_timeout is None:
        raw_timeout = os.getenv("DSPX_OPENAI_COMPAT_TIMEOUT", "30")
        try:
            selected_timeout = float(raw_timeout)
        except (TypeError, ValueError):
            raise ValueError("openai-compatible timeout is invalid") from None
    return create(
        normalized,
        model=selected_model,
        base_url=selected_base_url,
        timeout=selected_timeout,
        enable_tools=enable_tools,
        enable_reasoning=reasoning_enabled,
        enable_multimodal=enable_multimodal,
    )


def create_from_env(
    env_var: str = "DSPX_PROVIDER",
    *,
    allow_stub_default: bool = False,
    model: str | None = None,
    base_url: str | None = None,
    timeout: float | None = None,
    enable_tools: bool = True,
    enable_reasoning: bool | None = None,
    enable_multimodal: bool | None = None,
) -> DSPyTypedLMAdapter:
    """Resolve an explicit provider selection without live-provider fallback."""

    raw_name = os.getenv(env_var)
    if raw_name is None or not raw_name.strip():
        if not allow_stub_default:
            raise ProviderSelectionRequiredError(
                f"{env_var} must select one of: {', '.join(SUPPORTED_PROVIDER_NAMES)}"
            )
        name = "stub"
    else:
        name = raw_name.strip().lower()

    normalized = _validated_name(name)
    check_provider_allowed(normalized)
    if normalized == "openai-compatible":
        return create_configured(
            normalized,
            model=model,
            base_url=base_url,
            timeout=timeout,
            enable_tools=enable_tools,
            enable_reasoning=enable_reasoning,
            enable_multimodal=enable_multimodal,
        )
    if normalized != "stub":
        _raise_unsupported_or_unknown(normalized)
    if model is not None or base_url is not None or timeout is not None:
        raise ValueError("stub provider does not accept HTTP configuration")
    fixture_text = _explicit_replay_fixture_text()
    reasoning_enabled = (
        os.getenv("DSPX_ENABLE_REASONING", "").strip().lower() in {"1", "true", "yes"}
        if enable_reasoning is None
        else bool(enable_reasoning)
    )
    return DSPyTypedLMAdapter(
        StubProvider(
            model=_STUB_MODEL,
            explicit_response_text=fixture_text,
            supports_reasoning=reasoning_enabled,
        ),
        cache=False,
        enable_tools=enable_tools,
        enable_reasoning=reasoning_enabled,
        enable_multimodal=enable_multimodal,
    )


def capabilities(name: str) -> ProviderCapabilities:
    normalized = _validated_name(name)
    check_provider_allowed(normalized)
    if normalized == "stub":
        return _STUB_CAPABILITIES
    if normalized == "openai-compatible":
        return _OPENAI_COMPAT_CAPABILITIES
    _raise_unsupported_or_unknown(normalized)


def _explicit_replay_fixture_text() -> str | None:
    raw = os.getenv(_REPLAY_FIXTURE_ENV)
    if raw is None:
        return None
    if len(raw) > 1_000_000:
        raise ValueError("explicit replay fixture exceeds the size bound")
    try:
        payload: object = json.loads(raw)
    except json.JSONDecodeError:
        payload = _INVALID_FIXTURE
    # Refused outside the handler: the decode error's `.doc` is the raw fixture text,
    # so it must be neither the cause nor the context of the fixed error.
    if payload is _INVALID_FIXTURE:
        raise ValueError("explicit replay fixture must contain valid JSON")
    if not isinstance(payload, dict):
        raise ValueError("explicit replay fixture must contain a JSON object")
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def create_image_lm(session, *, transport=None):
    """Only nominal parent-bound sessions; no environment/TOML can select image mode."""
    from .image_worker import require_clean_boundary

    require_clean_boundary()
    import httpx
    from .image_admission import SyntheticImageAuthority, require
    from .image_custody import ImageCustodySession
    from .image_privacy import require_privacy

    active = require_privacy()
    active.check()
    require(
        type(session) is ImageCustodySession
        and active.context is session.context
        and active.session is session
        and not session.poisoned,
        "image_admission_invalid",
    )
    if type(session.authority) is SyntheticImageAuthority:
        require(type(transport) is httpx.MockTransport, "image_admission_invalid")
    record = session.record
    provider = OpenAICompatibleProvider(
        base_url=record["canonical_base_endpoint"],
        model=record["model"],
        timeout=record["deadlines"]["per_request_io_timeout_ms"] / 1000,
        _transport=transport,
        _image_session=session,
    )
    lm = DSPyTypedLMAdapter(provider, cache=False, callbacks=[])
    active.lm = lm
    return lm


def _validated_name(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError("provider name must be a string")
    normalized = name.strip().lower()
    if not _PROVIDER_NAME.fullmatch(normalized):
        raise UnknownProviderError("provider name is invalid")
    return normalized


def _raise_unsupported_or_unknown(name: str) -> Never:
    if name in REMOVED_PROVIDER_NAMES:
        raise UnsupportedProviderError(
            f"provider {name!r} is unsupported after the typed hard cutover; "
            f"supported={SUPPORTED_PROVIDER_NAMES!r}"
        )
    raise UnknownProviderError(
        f"unknown provider {name!r}; supported={SUPPORTED_PROVIDER_NAMES!r}"
    )
