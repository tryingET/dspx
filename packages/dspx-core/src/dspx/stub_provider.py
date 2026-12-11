# summary: "Implements a deterministic text-only DSPx provider with no DSPy inheritance or external effects."
# read_when:
#   - "Changing the typed-LM offline canary or deterministic provider event evidence."

from __future__ import annotations

from collections import deque
from _thread import RLock as ReentrantLock
from typing import TYPE_CHECKING, Final, cast

from .provider_contract import (
    EffectDisposition,
    ProviderAttemptEvent,
    ProviderInvocationError,
    ProviderMessage,
    ProviderRequest,
    ProviderResult,
    ProviderTextPart,
)

if TYPE_CHECKING:
    from .lm15_parts import (
        ProviderContentSummary,
        ProviderRichMessage,
        ProviderToolCallPart,
    )

_STATE_SCHEMA: Final = "dspx-provider-state-v1"
_PROVIDER_KIND: Final = "stub"


class StubProvider:
    """Credential-free provider canary owned by DSPx rather than DSPy."""

    def __init__(
        self,
        model: str = "stub/echo",
        *,
        explicit_response_text: str | None = None,
        explicit_reasoning: str | None = None,
        explicit_tool_calls: tuple[ProviderToolCallPart, ...] = (),
        supports_reasoning: bool | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("stub provider model must be non-empty")
        if (
            explicit_response_text is not None
            and len(explicit_response_text) > 1_000_000
        ):
            raise ValueError("explicit stub response exceeds the size bound")
        if explicit_reasoning is not None and (
            not isinstance(explicit_reasoning, str)
            or len(explicit_reasoning) > 1_000_000
        ):
            raise ValueError("explicit stub reasoning exceeds the size bound")
        if explicit_tool_calls:
            from .lm15_parts import ProviderToolCallPart

            if any(
                type(call) is not ProviderToolCallPart for call in explicit_tool_calls
            ):
                raise TypeError("explicit stub tool calls must be ProviderToolCallPart")
        self._model = model
        self._explicit_response_text = explicit_response_text
        self._explicit_reasoning = explicit_reasoning
        self._explicit_tool_calls = tuple(explicit_tool_calls)
        self._supports_native_reasoning = (
            explicit_reasoning is not None
            if supports_reasoning is None
            else bool(supports_reasoning)
        )
        self._operation_lock = ReentrantLock()
        self._events: deque[ProviderAttemptEvent] = deque(maxlen=64)
        self._content_summaries: deque[ProviderContentSummary] = deque(maxlen=64)
        self._attempt_total = 0
        self._terminal_effect: EffectDisposition | None = None
        self._indeterminate_latched = False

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

    def _record(self, event: ProviderAttemptEvent) -> None:
        self._attempt_total += 1
        self._terminal_effect = event.disposition
        self._events.append(event)

    def invoke(self, request: ProviderRequest) -> ProviderResult:
        with self._operation_lock:
            return self._invoke(request)

    def _invoke(self, request: ProviderRequest) -> ProviderResult:
        if self._indeterminate_latched:
            raise ProviderInvocationError(
                "DSPx stub provider invocation failed",
                disposition=EffectDisposition.EFFECT_INDETERMINATE,
                provider=_PROVIDER_KIND,
            ) from None
        requested_model = (
            request.model
            if type(request) is ProviderRequest
            and type(request.model) is str
            and 0 < len(request.model) <= 256
            and not any(char.isspace() for char in request.model)
            else "<invalid>"
        )
        try:
            from .lm15_parts import validate_rich_provider_request

            content_summary = validate_rich_provider_request(
                request, expected_model=self.model
            )
        except Exception:
            disposition = EffectDisposition.PREFLIGHT_REJECTED
            self._record(
                ProviderAttemptEvent(
                    provider_kind=_PROVIDER_KIND,
                    requested_model=requested_model,
                    observed_model=None,
                    dispatch_count=0,
                    disposition=disposition,
                )
            )
            raise ProviderInvocationError(
                "DSPx stub provider invocation failed",
                disposition=disposition,
                provider=_PROVIDER_KIND,
            ) from None
        text = (
            self._explicit_response_text
            if self._explicit_response_text is not None
            else ("" if self._explicit_tool_calls else self._render(request))
        )
        reasoning = self._explicit_reasoning
        tool_calls = self._explicit_tool_calls
        resp_counts: dict[str, int] = {}
        if reasoning:
            resp_counts["thinking"] = 1
        if text or not tool_calls:
            resp_counts["text"] = 1
        if tool_calls:
            resp_counts["tool_call"] = len(tool_calls)
        self._content_summaries.append(
            content_summary.with_response(
                response_part_counts=resp_counts,
                tool_call_names=[call.name for call in tool_calls],
                reasoning_chars=len(reasoning) if reasoning else 0,
            )
        )
        disposition = EffectDisposition.COMPLETED_SUCCESS
        self._record(
            ProviderAttemptEvent(
                provider_kind=_PROVIDER_KIND,
                requested_model=request.model,
                observed_model=self.model,
                dispatch_count=1,
                disposition=disposition,
            )
        )
        return ProviderResult(
            text=text,
            model=self.model,
            effect_disposition=disposition,
            usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            provider_data={"provider_kind": _PROVIDER_KIND},
            reasoning=reasoning,
            tool_calls=tool_calls,
            finish_reason="tool_call" if tool_calls else "stop",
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
            if self._indeterminate_latched:
                raise RuntimeError("indeterminate stub provider state is terminal")
            if (
                self._explicit_response_text is not None
                or self._explicit_reasoning is not None
                or self._explicit_tool_calls
            ):
                raise ValueError("explicit replay fixture state is not serializable")
            return {
                "schema": _STATE_SCHEMA,
                "kind": _PROVIDER_KIND,
                "model": self._model,
            }

    @classmethod
    def load_state(cls, state: dict[str, object]) -> StubProvider:
        if set(state) != {"schema", "kind", "model"}:
            raise ValueError("stub provider state contains unknown or missing fields")
        if state["schema"] != _STATE_SCHEMA or state["kind"] != _PROVIDER_KIND:
            raise ValueError("unsupported stub provider state")
        model = state["model"]
        if not isinstance(model, str):
            raise TypeError("stub provider state model must be a string")
        return cls(model=model)

    @staticmethod
    def _render_message(message: ProviderMessage | ProviderRichMessage) -> str:
        if type(message) is ProviderMessage:
            return message.text
        from .lm15_parts import (
            ProviderMediaPart,
            ProviderRichMessage,
            ProviderThinkingPart,
            ProviderToolCallPart,
            ProviderToolResultPart,
        )

        rich = cast(ProviderRichMessage, message)
        fragments: list[str] = []
        for part in rich.parts:
            if type(part) is ProviderTextPart:
                fragments.append(part.text)
            elif type(part) is ProviderThinkingPart:
                fragments.append(f"[thinking:{len(part.text)}]")
            elif type(part) is ProviderMediaPart:
                fragments.append(f"[{part.kind}:{part.media_type}:{part.sha256[:12]}]")
            elif type(part) is ProviderToolCallPart:
                fragments.append(f"[tool_call:{part.name}:{part.call_id}]")
            elif type(part) is ProviderToolResultPart:
                text_bits = [
                    sub.text
                    if type(sub) is ProviderTextPart
                    else f"[{sub.kind}:{sub.sha256[:12]}]"
                    for sub in part.content
                ]
                fragments.append(f"[tool_result:{part.call_id}:{''.join(text_bits)}]")
        return "".join(fragments)

    @classmethod
    def _render(cls, request: ProviderRequest) -> str:
        messages = cast(
            "tuple[ProviderMessage | ProviderRichMessage, ...]", request.messages
        )
        if len(messages) == 1 and messages[0].role == "user":
            return f"stub: {cls._render_message(messages[0])}"
        rendered = "\n".join(
            f"{message.role}: {cls._render_message(message)}" for message in messages
        )
        return f"stub: {rendered}".rstrip()
