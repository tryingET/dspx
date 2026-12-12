# summary: "Adapts one DSPx-owned provider port to DSPy 3.5's native lm15 Engine contract."
# read_when:
#   - "Changing DSPy lm15 requests, provider translation, LM state, copy, callbacks, or effect failures."

from __future__ import annotations

from _thread import RLock as ReentrantLock
from typing import Any, Final, cast

from dspy import BaseLM
from dspy.lm15 import (
    Request as LMRequest,
    Response as LMResponse,
    TransportError as LMTransportError,
    UnsupportedFeatureError as LMUnsupportedFeatureError,
)
from dspy.utils.callback import with_callbacks

from .openai_compatible_provider import OpenAICompatibleProvider
from .provider_contract import (
    EffectDisposition,
    Provider,
    ProviderInvocationError,
    ProviderRequest,
    ProviderResult,
)
from .stub_provider import StubProvider

_ADAPTER_STATE_SCHEMA: Final = "dspx-dspy-typed-lm-state-v1"
_ADAPTER_CLASS_PATH: Final = "dspx.dspy_typed_lm.DSPyTypedLMAdapter"


class _ProviderResultFailure(Exception):
    """Internal safe classification; provider-controlled exceptions never cross it."""

    def __init__(self, *, code: str) -> None:
        super().__init__(code)
        self.code = code


class DSPxLM15Engine:
    """Sync DSPy 3.5 lm15 Engine delegating to one DSPyTypedLMAdapter."""

    supports_response_schema: bool = False

    def __init__(self, adapter: DSPyTypedLMAdapter) -> None:
        self._adapter = adapter

    @property
    def supports_function_calling(self) -> bool:
        return self._adapter.enable_tools

    @property
    def supports_reasoning(self) -> bool:
        return self._adapter.enable_reasoning

    @property
    def supported_params(self) -> frozenset[str]:
        params: set[str] = set()
        if self._adapter.enable_tools:
            params.update({"tools", "tool_choice", "parallel_tool_calls"})
        if self._adapter.enable_reasoning:
            params.add("reasoning_effort")
        return frozenset(params)

    @property
    def supported_tool_result_media(self) -> frozenset[str]:
        return (
            frozenset({"image"})
            if self._adapter.enable_tools and self._adapter.enable_multimodal
            else frozenset()
        )

    def complete(self, request: LMRequest) -> LMResponse:
        return self._adapter.forward(request)


class _RefusingAsyncLM15Engine:
    """Async DSPy 3.5 lm15 Engine that fails closed before dispatch."""

    def __init__(self, adapter: DSPyTypedLMAdapter) -> None:
        self._adapter = adapter

    async def complete(self, request: LMRequest) -> LMResponse:
        return await self._adapter.aforward(request)


class DSPyTypedLMAdapter(BaseLM):
    """The sole DSPy subclass in the typed provider architecture (native lm15 Engine)."""

    def __init__(
        self,
        provider: Provider,
        *,
        cache: bool = True,
        callbacks: list[Any] | None = None,
        enable_tools: bool | None = None,
        enable_reasoning: bool | None = None,
        enable_multimodal: bool | None = None,
    ) -> None:
        if not isinstance(provider.model, str) or not provider.model.strip():
            raise ValueError("provider model must be a non-empty string")
        has_image_session = getattr(provider, "image_session", None) is not None
        self.enable_tools = (
            False
            if has_image_session
            else (True if enable_tools is None else bool(enable_tools))
        )
        default_multimodal = (
            not has_image_session and type(provider) is not StubProvider
        )
        self.enable_multimodal = (
            False
            if has_image_session
            else (
                default_multimodal
                if enable_multimodal is None
                else bool(enable_multimodal)
            )
        )
        default_reasoning = bool(getattr(provider, "supports_native_reasoning", False))
        self.enable_reasoning = (
            False
            if has_image_session
            else (
                default_reasoning
                if enable_reasoning is None
                else bool(enable_reasoning)
            )
        )
        super().__init__(
            model=provider.model,
            model_type="text",
            cache=cache,
            callbacks=callbacks,
            num_retries=0,
            engine=DSPxLM15Engine(self),
            async_engine=_RefusingAsyncLM15Engine(self),
        )
        self.provider = provider
        self._indeterminate_latched = False
        allowlisted_provider = (
            cast(StubProvider | OpenAICompatibleProvider, provider)
            if type(provider) in {StubProvider, OpenAICompatibleProvider}
            else None
        )
        self._operation_lock = (
            allowlisted_provider.operation_lock
            if allowlisted_provider is not None
            else ReentrantLock()
        )

    def __call__(self, *items: Any, **kwargs: Any) -> Any:
        session = getattr(self.provider, "image_session", None)
        if session is None:
            if not items and "request" in kwargs:
                req = kwargs.pop("request")
                return self._call_non_image(req, **kwargs)
            return self._call_non_image(*items, **kwargs)
        from .image_worker import require_clean_boundary

        require_clean_boundary()
        from .image_effects import invoke_image_lm

        return invoke_image_lm(self, items, kwargs)

    @with_callbacks
    def _call_non_image(
        self,
        prompt: LMRequest | str | None = None,
        *,
        cache: bool | None = None,
        rollout_id: Any = None,
        **options: Any,
    ) -> Any:
        """Enforce capability flags and indeterminate latch before DSPy cache lookup."""
        from dspy.clients.errors import error_boundary
        from dspy.clients.execution import execute, finalize, prepare

        call = prepare(self, prompt, options, cache=cache, rollout_id=rollout_id)
        with self._operation_lock:
            if self._indeterminate_latched:
                with error_boundary(
                    self.model,
                    provider=type(self.provider).__name__,
                    unexpected=True,
                ):
                    raise self._transport_error(
                        "DSPx provider invocation effect is indeterminate",
                        code=EffectDisposition.EFFECT_INDETERMINATE.value,
                    ) from None
            with error_boundary(
                self.model,
                provider=type(self.provider).__name__,
                unexpected=True,
            ):
                self._provider_request(call.request)
        return finalize(self, call, execute(self, call))

    def forward(self, request: LMRequest) -> LMResponse:
        """Serialize invocation through response construction and terminal latching."""

        if getattr(self.provider, "image_session", None) is not None:
            from .image_worker import require_clean_boundary

            require_clean_boundary()
        with self._operation_lock:
            return self._forward_locked(request)

    def _forward_locked(self, request: LMRequest) -> LMResponse:
        """Translate one validated lm15 Request and preserve effect disposition."""

        if self._indeterminate_latched:
            raise self._transport_error(
                "DSPx provider invocation effect is indeterminate",
                code=EffectDisposition.EFFECT_INDETERMINATE.value,
            ) from None
        if getattr(self.provider, "image_session", None) is not None:
            from .image_privacy import require_privacy
            from .provider_contract import image_request_from_lm

            active = require_privacy()
            active.check()
            provider_request = image_request_from_lm(request, active.session)
            return self._typed_response(self.provider.invoke(provider_request))
        provider_request = self._provider_request(request)
        normalized_error: LMTransportError | None = None
        try:
            result = self.provider.invoke(provider_request)
        except ProviderInvocationError as provider_error:
            code = (
                provider_error.disposition.value
                if isinstance(provider_error.disposition, EffectDisposition)
                else EffectDisposition.EFFECT_INDETERMINATE.value
            )
            if code == EffectDisposition.EFFECT_INDETERMINATE.value:
                self._latch_indeterminate()
            normalized_error = self._transport_error(
                "DSPx provider invocation failed", code=code
            )
        except Exception:
            self._latch_indeterminate()
            normalized_error = self._transport_error(
                "DSPx provider invocation effect is indeterminate",
                code=EffectDisposition.EFFECT_INDETERMINATE.value,
            )
        if normalized_error is not None:
            raise normalized_error from None

        try:
            return self._typed_response(result)
        except _ProviderResultFailure as result_failure:
            if result_failure.code == EffectDisposition.EFFECT_INDETERMINATE.value:
                self._latch_indeterminate()
            normalized_error = self._transport_error(
                "DSPx provider returned a classified failure",
                code=result_failure.code,
            )
        except Exception:
            self._latch_indeterminate()
            normalized_error = self._transport_error(
                "DSPx provider response processing is indeterminate",
                code=EffectDisposition.EFFECT_INDETERMINATE.value,
            )
        raise normalized_error from None

    async def acall(self, *args: Any, **kwargs: Any) -> Any:
        """Reject unsupported async before dispatch; never thread-wrap sync effects."""

        del args, kwargs
        raise LMUnsupportedFeatureError(
            "DSPx provider does not support native asynchronous invocation",
            feature="async",
            provider=type(self.provider).__name__,
        )

    async def aforward(self, request: LMRequest) -> LMResponse:
        """Reject unsupported async before dispatch; never thread-wrap sync effects."""

        del request
        raise LMUnsupportedFeatureError(
            "DSPx provider does not support native asynchronous invocation",
            feature="async",
            provider=type(self.provider).__name__,
        )

    def dump_state(self) -> dict[str, object]:
        with self._operation_lock:
            return self._dump_state_locked()

    def _dump_state_locked(self) -> dict[str, object]:
        """Return a secret-free trusted-local reconstruction state."""

        self._reject_latched_lifecycle("state")
        if type(self.provider) is not StubProvider:
            raise LMUnsupportedFeatureError(
                "DSPx typed provider state is unsupported for this provider",
                feature="state:provider",
                provider=type(self.provider).__name__,
            )
        provider_state = self.provider.dump_state()
        StubProvider.load_state(provider_state)
        return {
            "_dspy_lm_class": _ADAPTER_CLASS_PATH,
            "schema": _ADAPTER_STATE_SCHEMA,
            "model": self.model,
            "model_type": "text",
            "cache": self.cache,
            "num_retries": self.num_retries,
            "provider_state": provider_state,
        }

    @classmethod
    def load_state(
        cls,
        state: dict[str, Any],
        *,
        allow_custom_lm_class: bool = False,
    ) -> DSPyTypedLMAdapter:
        """Reconstruct only an exact allowlisted DSPx provider descriptor."""

        del allow_custom_lm_class
        payload = dict(state)
        class_path = payload.pop("_dspy_lm_class", _ADAPTER_CLASS_PATH)
        expected = {
            "schema",
            "model",
            "model_type",
            "cache",
            "num_retries",
            "provider_state",
        }
        if set(payload) != expected:
            raise ValueError("typed LM state contains unknown or missing fields")
        if class_path != _ADAPTER_CLASS_PATH:
            raise ValueError("typed LM state names an unexpected adapter class")
        if payload["schema"] != _ADAPTER_STATE_SCHEMA:
            raise ValueError("unsupported typed LM state schema")
        if payload["model_type"] != "text":
            raise ValueError("typed LM state model_type must be text")
        provider_state = payload["provider_state"]
        if not isinstance(provider_state, dict):
            raise TypeError("typed LM provider_state must be a mapping")
        provider = cls._load_provider_state(cast(dict[str, object], provider_state))
        if payload["model"] != provider.model:
            raise ValueError("typed LM state model does not match provider state")
        cache = payload["cache"]
        num_retries = payload["num_retries"]
        if not isinstance(cache, bool) or not isinstance(num_retries, int):
            raise TypeError("typed LM cache and num_retries have invalid types")
        if num_retries != 0:
            raise ValueError("typed LM state retries must remain disabled")
        return cls(provider, cache=cache)

    def copy(self, **kwargs: Any) -> DSPyTypedLMAdapter:
        with self._operation_lock:
            return self._copy_locked(**kwargs)

    def _copy_locked(self, **kwargs: Any) -> DSPyTypedLMAdapter:
        """Preserve DSPy copy semantics without aliasing provider or engine state."""

        self._reject_latched_lifecycle("copy")
        unsupported_updates = sorted(set(kwargs) - {"cache"})
        if unsupported_updates:
            raise LMUnsupportedFeatureError(
                "DSPx typed provider copy received unsupported state updates",
                feature=",".join(f"copy:{key}" for key in unsupported_updates),
                provider=type(self.provider).__name__,
            )
        if "cache" in kwargs and not isinstance(kwargs["cache"], bool):
            raise TypeError("typed LM copy cache must be a boolean")
        if type(self.provider) is not StubProvider:
            raise LMUnsupportedFeatureError(
                "DSPx typed provider copy is unsupported for this provider",
                feature="copy:provider",
                provider=type(self.provider).__name__,
            )
        copied_provider = cast(
            StubProvider, self._load_provider_state(self.provider.dump_state())
        )
        new_cache = kwargs.get("cache", self.cache)
        return DSPyTypedLMAdapter(
            copied_provider,
            cache=new_cache,
            callbacks=list(self.callbacks) if self.callbacks else None,
            enable_tools=self.enable_tools,
            enable_reasoning=self.enable_reasoning,
            enable_multimodal=self.enable_multimodal,
        )

    def _latch_indeterminate(self) -> None:
        self._indeterminate_latched = True
        if type(self.provider) in {StubProvider, OpenAICompatibleProvider}:
            provider = cast(StubProvider | OpenAICompatibleProvider, self.provider)
            provider.latch_indeterminate_after_dispatch()

    def _reject_latched_lifecycle(self, operation: str) -> None:
        if self._indeterminate_latched:
            raise LMUnsupportedFeatureError(
                "DSPx indeterminate provider lifecycle is terminal",
                feature=f"{operation}:effect_indeterminate",
                provider=type(self.provider).__name__,
            )

    def _provider_request(self, request: LMRequest) -> ProviderRequest:
        from .lm15_translation import lm15_request_to_provider

        provider_request, _ = lm15_request_to_provider(
            request,
            expected_model=self.model,
            provider_name=type(self.provider).__name__,
            allow_tools=self.enable_tools,
            allow_reasoning=self.enable_reasoning,
            allow_multimodal=self.enable_multimodal,
        )
        return provider_request

    def _typed_response(self, result: ProviderResult) -> LMResponse:
        from .image_effects import typed_provider_response

        return typed_provider_response(self, result)

    def _transport_error(self, message: str, *, code: str) -> LMTransportError:
        return LMTransportError(
            message,
            code=code,
            provider=type(self.provider).__name__,
        )

    @staticmethod
    def _load_provider_state(state: dict[str, object]) -> Provider:
        if state.get("kind") != "stub":
            raise ValueError("typed LM state names an unsupported provider kind")
        return StubProvider.load_state(state)
