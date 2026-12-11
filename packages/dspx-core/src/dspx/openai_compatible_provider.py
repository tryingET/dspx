# summary: "Implements the bounded loopback-only OpenAI-compatible DSPx provider port."
# read_when:
#   - "Changing local OpenAI-compatible HTTP dispatch, response validation, or effects."

from __future__ import annotations

from collections import deque
from _thread import RLock as ReentrantLock
import ipaddress
import json
import math
import re
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit, urlunsplit

import httpx

from .policy import (
    allow_network_mutate,
    check_capability,
    check_provider_allowed,
    max_timeout,
)
from .provider_contract import (
    EffectDisposition,
    ImageClientBinding,
    ProviderAttemptEvent,
    ProviderInvocationError,
    ProviderRequest,
    ProviderResult,
    requested_model_for_event,
)

if TYPE_CHECKING:
    from .lm15_openai_codec import (
        OpenAIResponseValidationError as _ResponseFailure,  # noqa: F401
    )
    from .lm15_parts import ProviderContentSummary, ProviderRefusalPart


def __getattr__(name: str) -> Any:
    if name == "_ResponseFailure":
        from .lm15_openai_codec import OpenAIResponseValidationError

        return OpenAIResponseValidationError
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_PROVIDER_KIND: Final = "openai-compatible"
_FAILURE_MESSAGE: Final = "DSPx openai-compatible provider invocation failed"
_MAX_MODEL_CHARS: Final = 256
_MAX_RESPONSE_BYTES: Final = 2_000_000
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_~-]+(?:\.[A-Za-z0-9_~-]+)*$")


def _default_transport() -> httpx.BaseTransport:
    return httpx.HTTPTransport(trust_env=False, retries=0)


class OpenAICompatibleProvider:
    """One synchronous loopback-only chat-completions transport with no DSPy inheritance."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout: float = 30.0,
        supports_reasoning: bool = False,
        _transport: httpx.BaseTransport | None = None,
        _image_session: object | None = None,
    ) -> None:
        if _image_session is not None:
            from .image_admission import validate_image_provider_binding

            validate_image_provider_binding(
                _image_session,
                model=model,
                base_url=base_url,
                transport=_transport,
            )
        self.image_session = _image_session
        self._supports_native_reasoning = (
            False if _image_session is not None else bool(supports_reasoning)
        )
        self._base_url, self._endpoint = _validated_endpoint(base_url)
        self._model = _validated_model(model)
        configured_timeout = _validated_timeout(timeout)
        policy_cap = max_timeout()
        self._effective_timeout = (
            min(configured_timeout, policy_cap)
            if policy_cap is not None
            else configured_timeout
        )
        if _transport is not None and not isinstance(_transport, httpx.BaseTransport):
            raise TypeError("test transport must implement httpx.BaseTransport")
        transport = _transport if _transport is not None else _default_transport()
        self._client = httpx.Client(
            auth=None,
            cookies=None,
            timeout=self._effective_timeout,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )
        self._operation_lock = ReentrantLock()
        self._events: deque[ProviderAttemptEvent] = deque(maxlen=64)
        self._content_summaries: deque[ProviderContentSummary] = deque(maxlen=64)
        self._attempt_total = 0
        self._terminal_effect: EffectDisposition | None = None
        self._indeterminate_latched = False
        self._image_client_binding = ImageClientBinding.for_session(
            _image_session, self._client, transport
        )

    @property
    def supports_native_reasoning(self) -> bool:
        with self._operation_lock:
            return self._supports_native_reasoning

    @property
    def content_summaries(self) -> tuple[ProviderContentSummary, ...]:
        with self._operation_lock:
            return tuple(self._content_summaries)

    @property
    def operation_lock(self) -> ReentrantLock:
        return self._operation_lock

    @property
    def model(self) -> str:
        with self._operation_lock:
            return self._model

    @property
    def base_endpoint(self) -> str:
        with self._operation_lock:
            return self._base_url

    @property
    def effective_timeout(self) -> float:
        with self._operation_lock:
            return self._effective_timeout

    @property
    def provider_events(self) -> tuple[ProviderAttemptEvent, ...]:
        with self._operation_lock:
            return tuple(self._events)

    @property
    def attempt_total(self) -> int:
        with self._operation_lock:
            return self._attempt_total

    @property
    def attempts_truncated(self) -> bool:
        with self._operation_lock:
            return self._attempt_total > len(self._events)

    @property
    def terminal_effect(self) -> EffectDisposition | None:
        with self._operation_lock:
            return self._terminal_effect

    def invoke(self, request: ProviderRequest) -> ProviderResult:
        """Serialize one complete direct invocation through terminal classification."""

        if self.image_session is not None:  # lazy: text never loads image modules
            from .image_effects import invoke_image_provider

            return invoke_image_provider(self, request)
        with self._operation_lock:
            return self._invoke(request)

    def _invoke(self, request: ProviderRequest) -> ProviderResult:
        """Dispatch exactly once after complete local validation and never retry."""

        if self._indeterminate_latched:
            raise ProviderInvocationError(
                _FAILURE_MESSAGE,
                disposition=EffectDisposition.EFFECT_INDETERMINATE,
                provider=_PROVIDER_KIND,
            ) from None

        requested_model = requested_model_for_event(request, _validated_model)
        try:
            payload, content_summary = self._request_payload_with_summary(request)
            canonical_base, canonical_endpoint = _validated_endpoint(self._base_url)
            if canonical_base != self._base_url or canonical_endpoint != self._endpoint:
                raise ValueError("provider endpoint identity changed")
            if not allow_network_mutate():
                raise PermissionError(
                    "network mutation requires explicit policy opt-in"
                )
            check_provider_allowed(_PROVIDER_KIND)
            check_capability("network.mutate")
            http_request = httpx.Request(
                "POST",
                canonical_endpoint,
                headers={"Content-Type": "application/json"},
                content=json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8"),
            )
        except Exception:
            self._fail(
                requested_model=requested_model,
                observed_model=None,
                dispatch_count=0,
                disposition=EffectDisposition.PREFLIGHT_REJECTED,
            )

        try:
            response = self._client.send(http_request, stream=True)
        except Exception:
            self._fail(
                requested_model=requested_model,
                observed_model=None,
                dispatch_count=1,
                disposition=EffectDisposition.EFFECT_INDETERMINATE,
            )

        try:
            status_code = int(response.status_code)
            body = _read_bounded(response)
        except Exception:
            failure = EffectDisposition.EFFECT_INDETERMINATE
        else:
            failure = None
        finally:
            try:
                response.close()
            except Exception:
                pass
        if failure is not None:
            self._fail(
                requested_model=requested_model,
                observed_model=None,
                dispatch_count=1,
                disposition=failure,
            )

        if not 200 <= status_code < 300:
            self._fail(
                requested_model=requested_model,
                observed_model=None,
                dispatch_count=1,
                disposition=EffectDisposition.COMPLETED_FAILURE,
            )

        from .lm15_openai_codec import (
            OpenAIResponseValidationError as _ResponseFailure,
            parse_openai_chat_response,
        )

        try:
            parsed = parse_openai_chat_response(body, expected_model=self.model)
        except _ResponseFailure as exc:
            observed_model = exc.observed_model
            failure = EffectDisposition.COMPLETED_FAILURE
        except Exception:
            observed_model = None
            failure = EffectDisposition.COMPLETED_FAILURE
        else:
            observed_model = parsed.observed_model
            failure = None
        if failure is not None:
            self._fail(
                requested_model=requested_model,
                observed_model=observed_model,
                dispatch_count=1,
                disposition=failure,
            )

        resp_counts: dict[str, int] = {}
        if parsed.reasoning:
            resp_counts["thinking"] = 1
        if parsed.refusal:
            resp_counts["refusal"] = 1
        elif parsed.text or not parsed.tool_calls:
            resp_counts["text"] = 1
        if parsed.tool_calls:
            resp_counts["tool_call"] = len(parsed.tool_calls)
        self._content_summaries.append(
            content_summary.with_response(
                response_part_counts=resp_counts,
                tool_call_names=[call.name for call in parsed.tool_calls],
                reasoning_chars=len(parsed.reasoning) if parsed.reasoning else 0,
            )
        )
        disposition = EffectDisposition.COMPLETED_SUCCESS
        self._record(
            requested_model=requested_model,
            observed_model=observed_model,
            dispatch_count=1,
            disposition=disposition,
        )
        if parsed.refusal:
            from .lm15_parts import ProviderRefusalPart

            extra_parts: tuple[ProviderRefusalPart, ...] = (
                ProviderRefusalPart(text=parsed.refusal),
            )
        else:
            extra_parts = ()
        return ProviderResult(
            text=parsed.text,
            model=self.model,
            effect_disposition=disposition,
            usage=parsed.usage,
            provider_data={"provider_kind": _PROVIDER_KIND},
            reasoning=parsed.reasoning,
            tool_calls=parsed.tool_calls,
            finish_reason=parsed.finish_reason,
            parts=extra_parts,
        )

    def latch_indeterminate_after_dispatch(self) -> None:
        """Reclassify only the latest dispatched attempt without adding an attempt."""

        with self._operation_lock:
            self._indeterminate_latched = True
            if not self._events or self._events[-1].dispatch_count != 1:
                return
            latest = self._events[-1]
            self._events[-1] = ProviderAttemptEvent(
                provider_kind=latest.provider_kind,
                requested_model=latest.requested_model,
                observed_model=latest.observed_model,
                dispatch_count=latest.dispatch_count,
                disposition=EffectDisposition.EFFECT_INDETERMINATE,
            )
            self._terminal_effect = EffectDisposition.EFFECT_INDETERMINATE

    def dump_state(self) -> dict[str, object]:
        with self._operation_lock:
            raise RuntimeError("openai-compatible provider state is unsupported")

    def close(self) -> None:
        with self._operation_lock:
            self._client.close()

    def _request_payload_with_summary(
        self, request: ProviderRequest
    ) -> tuple[dict[str, object], ProviderContentSummary]:
        from .lm15_openai_codec import openai_chat_request_payload

        return openai_chat_request_payload(request, model=self.model)

    def _request_payload(self, request: ProviderRequest) -> dict[str, object]:
        payload, _ = self._request_payload_with_summary(request)
        return payload

    def _validated_response(self, body: bytes) -> tuple[str, dict[str, int], str]:
        from .lm15_openai_codec import (
            OpenAIResponseValidationError as _ResponseFailure,
            parse_openai_chat_response,
        )

        parsed = parse_openai_chat_response(body, expected_model=self.model)
        if parsed.tool_calls or parsed.refusal is not None:
            raise _ResponseFailure(parsed.observed_model)
        return parsed.text, parsed.usage, parsed.observed_model

    def _record(
        self,
        *,
        requested_model: str,
        observed_model: str | None,
        dispatch_count: int,
        disposition: EffectDisposition,
    ) -> None:
        self._attempt_total += 1
        self._terminal_effect = disposition
        if disposition is EffectDisposition.EFFECT_INDETERMINATE:
            self._indeterminate_latched = True
        self._events.append(
            ProviderAttemptEvent(
                provider_kind=_PROVIDER_KIND,
                requested_model=requested_model,
                observed_model=observed_model,
                dispatch_count=dispatch_count,
                disposition=disposition,
            )
        )

    def _fail(
        self,
        *,
        requested_model: str,
        observed_model: str | None,
        dispatch_count: int,
        disposition: EffectDisposition,
    ) -> None:
        self._record(
            requested_model=requested_model,
            observed_model=observed_model,
            dispatch_count=dispatch_count,
            disposition=disposition,
        )
        raise ProviderInvocationError(
            _FAILURE_MESSAGE,
            disposition=disposition,
            provider=_PROVIDER_KIND,
        ) from None


def _validated_endpoint(base_url: str) -> tuple[str, str]:
    if (
        not isinstance(base_url, str)
        or not base_url
        or base_url != base_url.strip()
        or any(
            char.isspace() or ord(char) < 32 or ord(char) == 127 for char in base_url
        )
    ):
        raise ValueError("base URL must be a bounded canonical string")
    try:
        parsed = urlsplit(base_url)
        host = parsed.hostname
        port = parsed.port
        username = parsed.username
        password = parsed.password
        if host is None or "%" in host:
            raise ValueError("scoped or absent host")
        address = ipaddress.ip_address(host)
    except (TypeError, ValueError):
        raise ValueError(
            "base URL must use an IP-literal loopback HTTP origin"
        ) from None
    path = parsed.path
    segments = path.strip("/").split("/") if path.strip("/") else []
    if (
        parsed.scheme != "http"
        or not address.is_loopback
        or username is not None
        or password is not None
        or parsed.query
        or parsed.fragment
        or port == 0
        or "\\" in path
        or "%" in path
        or "//" in path
        or any(segment in {".", ".."} for segment in segments)
        or any(not _PATH_SEGMENT.fullmatch(segment) for segment in segments)
        or [segment.lower() for segment in segments[-2:]] == ["chat", "completions"]
    ):
        raise ValueError("base URL must use an unambiguous loopback HTTP endpoint")
    netloc = f"[{address.compressed}]" if address.version == 6 else address.compressed
    if port is not None:
        netloc = f"{netloc}:{port}"
    base_path = "/" + "/".join(segments) if segments else ""
    canonical_base = urlunsplit(("http", netloc, base_path, "", ""))
    endpoint = urlunsplit(("http", netloc, f"{base_path}/chat/completions", "", ""))
    return canonical_base, endpoint


def _validated_model(model: str) -> str:
    if (
        not isinstance(model, str)
        or not model
        or len(model) > _MAX_MODEL_CHARS
        or model != model.strip()
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in model)
    ):
        raise ValueError("model must be a bounded canonical non-empty string")
    return model


def _validated_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(float(timeout))
        or float(timeout) <= 0
    ):
        raise ValueError("timeout must be a positive finite number")
    return float(timeout)


def _read_bounded(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        if not isinstance(chunk, bytes):
            raise TypeError("HTTP response chunk is not bytes")
        size += len(chunk)
        if size > _MAX_RESPONSE_BYTES:
            raise ValueError("HTTP response exceeds the byte bound")
        chunks.append(chunk)
    return b"".join(chunks)
