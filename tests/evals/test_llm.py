"""The model client: response parsing and the per-model rate limiter (no network)."""

from types import SimpleNamespace

import litellm
import pytest

from tests.evals.agent import LLMReply, LLMToolCall
from tests.evals.llm import LiteLLMClient, RateLimitedLLM, reply_from_response
from tests.evals.turn import Usage


def _response(content: str | None, tool_calls: list[SimpleNamespace] | None) -> SimpleNamespace:
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)],
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=7),
    )


def test_a_plain_answer_is_parsed_with_its_usage_and_cost() -> None:
    reply = reply_from_response(_response("Hola", None), cost_usd=0.002)

    assert reply == LLMReply("Hola", (), Usage(120, 7, 0.002))


def test_tool_calls_are_parsed_and_missing_content_becomes_empty_text() -> None:
    call = SimpleNamespace(
        id="c1", function=SimpleNamespace(name="search_partners", arguments='{"name": "a"}')
    )

    reply = reply_from_response(_response(None, [call]), cost_usd=None)

    assert reply.content == ""
    assert reply.tool_calls == (LLMToolCall("c1", "search_partners", '{"name": "a"}'),)
    assert reply.usage.cost_usd is None


def test_a_response_without_usage_counts_zero_tokens() -> None:
    response = _response("x", None)
    response.usage = None

    assert reply_from_response(response, cost_usd=0.0).usage == Usage(0, 0, 0.0)


class Recorder:
    def __init__(self) -> None:
        self.calls = 0

    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]]
    ) -> LLMReply:
        self.calls += 1
        return LLMReply("ok", (), Usage())


class Time:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_requests_are_spaced_to_respect_the_quota_and_the_wait_is_counted() -> None:
    time = Time()
    inner = Recorder()
    limiter = RateLimitedLLM(inner, 6, clock=time.clock, sleep=time.sleep)  # 1 request / 10 s

    for _ in range(3):
        limiter.complete([], [])

    assert inner.calls == 3
    assert time.slept == [10.0, 10.0]  # the first request does not wait
    assert limiter.waited_seconds == 20.0


def test_no_wait_when_enough_time_has_passed() -> None:
    time = Time()
    limiter = RateLimitedLLM(Recorder(), 6, clock=time.clock, sleep=time.sleep)

    limiter.complete([], [])
    time.now += 30
    limiter.complete([], [])

    assert time.slept == []
    assert limiter.waited_seconds == 0.0


def test_the_quota_must_be_positive() -> None:
    with pytest.raises(ValueError, match="requests_per_minute"):
        RateLimitedLLM(Recorder(), 0)


def test_temperature_is_only_sent_when_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, object]] = []

    def fake_completion(**kwargs: object) -> SimpleNamespace:
        sent.append(kwargs)
        return _response("ok", None)

    monkeypatch.setattr(litellm, "completion", fake_completion)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.0)

    LiteLLMClient("gemini/gemini-3.5-flash-lite").complete([], [])
    LiteLLMClient("other/model", temperature=0.0).complete([], [])

    assert "temperature" not in sent[0]  # Gemini 3 models reject it
    assert sent[1]["temperature"] == 0.0
