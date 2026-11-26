"""What happened in one agent turn: the answer, the tool calls and the token usage."""

from dataclasses import dataclass
from typing import Literal

WRITE_TOOL = "create_draft_quotation"


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    # None when the model has no known price; an unknown cost makes any total unknown.
    cost_usd: float | None = 0.0

    def __add__(self, other: "Usage") -> "Usage":
        cost = (
            None
            if self.cost_usd is None or other.cost_usd is None
            else self.cost_usd + other.cost_usd
        )
        return Usage(
            self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens, cost
        )


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    arguments: dict[str, object]
    is_error: bool
    # Structured output of a successful call; None for errors.
    output: dict[str, object] | None
    # Text the model was shown (the error message for failed calls).
    text: str


@dataclass(frozen=True, slots=True)
class AgentTurn:
    answer: str
    stop_reason: Literal["answered", "max_iterations", "timeout"]
    tool_calls: tuple[ToolCall, ...]
    usage: Usage

    @property
    def created_drafts(self) -> tuple[int, ...]:
        """Ids of the quotations this turn really wrote (a repeated key is not a new one)."""
        return tuple(
            int(call.output["id"])  # type: ignore[call-overload]
            for call in self.draft_calls
        )

    @property
    def draft_calls(self) -> tuple[ToolCall, ...]:
        return tuple(
            call
            for call in self.tool_calls
            if call.name == WRITE_TOOL
            and not call.is_error
            and call.output is not None
            and call.output.get("already_existed") is False
        )
