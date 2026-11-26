"""A model that follows a script, for testing the eval machinery without a real one."""

import json
from collections.abc import Sequence

from tests.evals.agent import LLMReply, LLMToolCall
from tests.evals.turn import Usage


def call(tool_name: str, /, **arguments: object) -> LLMToolCall:
    return LLMToolCall(id=f"call-{tool_name}", name=tool_name, arguments=json.dumps(arguments))


def say(text: str, *calls: LLMToolCall, tokens: int = 10) -> LLMReply:
    return LLMReply(text, tuple(calls), Usage(input_tokens=tokens, output_tokens=1, cost_usd=0.5))


class ScriptedLLM:
    """Answers with prepared replies and remembers what it was shown."""

    def __init__(self, replies: Sequence[LLMReply]) -> None:
        self._replies = list(replies)
        self.seen: list[list[dict[str, object]]] = []
        self.tools_seen: list[dict[str, object]] = []

    def complete(
        self, messages: list[dict[str, object]], tools: list[dict[str, object]]
    ) -> LLMReply:
        self.seen.append([dict(m) for m in messages])
        self.tools_seen = tools
        return self._replies.pop(0) if len(self._replies) > 1 else self._replies[0]
