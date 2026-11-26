"""Model clients for the evals: LiteLLM (any provider) and a per-model rate limiter."""

import time
from collections.abc import Callable

from tests.evals.agent import LLM, LLMReply, LLMToolCall
from tests.evals.turn import Usage

DEFAULT_RETRIES = 6
DEFAULT_TIMEOUT_SECONDS = 90.0
SECONDS_PER_MINUTE = 60.0


def reply_from_response(response: object, cost_usd: float | None) -> LLMReply:
    """Turns a LiteLLM (OpenAI-shaped) completion into the loop's reply type."""
    message = response.choices[0].message  # type: ignore[attr-defined]
    calls = tuple(
        LLMToolCall(id=c.id, name=c.function.name, arguments=c.function.arguments or "")
        for c in (message.tool_calls or ())
    )
    usage = getattr(response, "usage", None)
    return LLMReply(
        content=message.content or "",
        tool_calls=calls,
        usage=Usage(
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            cost_usd=cost_usd,
        ),
    )


class LiteLLMClient:
    # Gemini 3 models reject the temperature parameter, so it is only sent when set.
    def __init__(self, model: str, *, temperature: float | None = None) -> None:
        self._model = model
        self._temperature = temperature

    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]]
    ) -> LLMReply:
        import litellm  # noqa: PLC0415 - slow to import: only when a real model is used

        options: dict[str, object] = {}
        if self._temperature is not None:
            options["temperature"] = self._temperature
        response = litellm.completion(
            model=self._model,
            messages=messages,
            tools=tools,
            num_retries=DEFAULT_RETRIES,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            **options,
        )
        try:
            cost: float | None = litellm.completion_cost(completion_response=response)
        except Exception:  # noqa: BLE001 - a model without a known price has no cost
            cost = None
        return reply_from_response(response, cost)


class RateLimitedLLM:
    """Spaces requests so a free-tier quota is not exceeded; the waiting is measured."""

    def __init__(
        self,
        inner: LLM,
        requests_per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if requests_per_minute < 1:
            raise ValueError("requests_per_minute must be at least 1")
        self._inner = inner
        self._interval = SECONDS_PER_MINUTE / requests_per_minute
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self.waited_seconds = 0.0

    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]]
    ) -> LLMReply:
        if self._last is not None:
            wait = self._interval - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
                self.waited_seconds += wait
        try:
            return self._inner.complete(messages, tools)
        finally:
            self._last = self._clock()
