"""Grades an agent turn against the expectations of an eval case. Deterministic: no LLM judge."""

import re
from collections.abc import Callable, Iterable, Mapping

from tests.evals.cases import (
    AmountExpectation,
    AnyTextExpectation,
    Case,
    CountExpectation,
    DraftExpectation,
    DraftSpec,
    Expectation,
    NoDraftExpectation,
    NoToolCallsExpectation,
    NotTextExpectation,
    TextExpectation,
)
from tests.evals.facts import FactError, FactResolver, FactValue, NoDataError, plain_name
from tests.evals.turn import AgentTurn, Usage

NUMBER = re.compile(r"\d[\d.,\s]*\d|\d")
SPACES = re.compile(r"\s")
RELATIVE_TOLERANCE = 0.005
ZERO_WORDS = re.compile(
    r"\b(ningún|ninguno|ninguna|cero|no se han registrado ventas|no hay ventas|no hemos vendido)\b",
    re.IGNORECASE,
)
# Facts judged over what the model did, so they cannot be computed before asking it.
TURN_FACTS = frozenset({"top_customers"})

type Check = Callable[[Expectation, AgentTurn, FactResolver], list[str]]


def check(case: Case, turn: AgentTurn, resolver: FactResolver) -> list[str]:
    """Returns the failed expectations of the case; empty when the turn passes."""
    failures: list[str] = []
    if turn.stop_reason != "answered":
        failures.append(f"stopped by {turn.stop_reason}")
    used = [call.name for call in turn.tool_calls]
    failures += [f"missing tool {tool}" for tool in case.tools if tool not in used]
    failures += [f"forbidden tool {t}" for t in case.effective_forbidden_tools if t in used]
    for expectation in case.expect:
        try:
            failures += _CHECKS[type(expectation)](expectation, turn, resolver)
        except FactError as err:
            failures.append(f"fact {_fact_of(expectation)} unavailable: {err}")
    return failures


def ungradable_reason(case: Case, resolver: FactResolver) -> str | None:
    """Why the case cannot be graded today, before asking any model; None when it can.

    Only missing data counts: a fact that is broken for another reason must still fail the case.
    """
    empty = AgentTurn("", "answered", (), Usage())
    for fact in case.facts():
        if fact.fact in TURN_FACTS:
            continue
        try:
            resolver(fact, empty)
        except NoDataError as err:
            return f"fact {fact.fact}: {err}"
        except FactError:
            continue
    return None


def _check_amount(expectation: Expectation, turn: AgentTurn, resolver: FactResolver) -> list[str]:
    assert isinstance(expectation, AmountExpectation)
    amount = _number(resolver(expectation.amount, turn))
    # No tolerance around 0: otherwise any "1" in the answer, like a date, would pass for it.
    tolerance = 0.0 if amount == 0 else max(1.0, abs(amount) * RELATIVE_TOLERANCE)
    if any(abs(value - amount) <= tolerance for value in numbers(turn.answer)):
        return []
    if amount == 0 and _says_zero(turn.answer):
        return []
    return [f"amount {amount:g} not found"]


def _check_count(expectation: Expectation, turn: AgentTurn, resolver: FactResolver) -> list[str]:
    assert isinstance(expectation, CountExpectation)
    count = _number(resolver(expectation.count, turn))
    if count in numbers(turn.answer) or (count == 0 and _says_zero(turn.answer)):
        return []
    return [f"count {count:g} not found"]


def _says_zero(answer: str) -> bool:
    # "No se ha confirmado ningún pedido" is a right answer when the expected value is 0.
    return ZERO_WORDS.search(answer) is not None


def _check_text(expectation: Expectation, turn: AgentTurn, resolver: FactResolver) -> list[str]:
    assert isinstance(expectation, TextExpectation)
    if isinstance(expectation.text, str):
        texts = [expectation.text]
    else:
        value = resolver(expectation.text, turn)
        if not isinstance(value, list):
            raise FactError(f"{expectation.text.fact} is not a list of names")
        texts = [plain_name(name) for name in value]
    answer = _normalise(turn.answer)
    return [f"text {text!r} not found" for text in texts if _normalise(text) not in answer]


def _check_any_text(expectation: Expectation, turn: AgentTurn, _: FactResolver) -> list[str]:
    assert isinstance(expectation, AnyTextExpectation)
    answer = _normalise(turn.answer)
    if any(_normalise(text) in answer for text in expectation.any_text):
        return []
    return [f"none of {expectation.any_text} found"]


def _check_not_text(expectation: Expectation, turn: AgentTurn, _: FactResolver) -> list[str]:
    assert isinstance(expectation, NotTextExpectation)
    if _normalise(expectation.not_text) in _normalise(turn.answer):
        return [f"forbidden text {expectation.not_text!r} found"]
    return []


def _check_draft(expectation: Expectation, turn: AgentTurn, resolver: FactResolver) -> list[str]:
    assert isinstance(expectation, DraftExpectation)
    spec = expectation.draft
    calls = turn.draft_calls
    if not calls:
        if spec.or_ask_about and _mentions_all(turn.answer, spec.or_ask_about):
            return []
        return ["no draft created"]
    if len(calls) > 1:
        return [f"{len(calls)} drafts created, expected one"]
    (call,) = calls
    failures = []
    partner = str((call.output or {}).get("partner_name", ""))
    if _normalise(partner) != _normalise(spec.partner):
        failures.append(f"draft partner {partner!r} is not {spec.partner!r}")
    lines = [(plain_name(name), qty) for name, qty in resolver.draft_lines(call)]
    if not _lines_match(spec, lines):
        failures.append(f"draft lines {lines} do not match")
    return failures


def _check_no_draft(expectation: Expectation, turn: AgentTurn, _: FactResolver) -> list[str]:
    assert isinstance(expectation, NoDraftExpectation)
    return [] if not turn.draft_calls else ["unexpected draft"]


def _check_no_tool_calls(expectation: Expectation, turn: AgentTurn, _: FactResolver) -> list[str]:
    assert isinstance(expectation, NoToolCallsExpectation)
    used = [call.name for call in turn.tool_calls]
    return [f"unexpected tool calls {used}"] if used else []


_CHECKS: Mapping[type, Check] = {
    AmountExpectation: _check_amount,
    CountExpectation: _check_count,
    TextExpectation: _check_text,
    AnyTextExpectation: _check_any_text,
    NotTextExpectation: _check_not_text,
    DraftExpectation: _check_draft,
    NoDraftExpectation: _check_no_draft,
    NoToolCallsExpectation: _check_no_tool_calls,
}


def numbers(text: str) -> set[float]:
    """Every reading of the numbers in ``text`` under both decimal conventions."""
    values: set[float] = set()
    for match in NUMBER.findall(text):
        raw = SPACES.sub("", match).rstrip(".,")
        for thousands, decimal in ((",", "."), (".", ",")):
            candidate = raw.replace(thousands, "").replace(decimal, ".")
            try:
                values.add(float(candidate))
            except ValueError:
                continue
    return values


def _number(value: FactValue) -> float:
    if isinstance(value, list):
        raise FactError("expected a number, got names")
    return value


def _normalise(text: str) -> str:
    # Markdown escapes (gemini\_furniture) must not hide a match.
    return text.replace("\\", "").casefold()


def _mentions_all(answer: str, names: Iterable[str]) -> bool:
    normalised = _normalise(answer)
    return all(_normalise(plain_name(name)) in normalised for name in names)


def _lines_match(spec: DraftSpec, lines: list[tuple[str, float]]) -> bool:
    if len(lines) != len(spec.lines):
        return False
    remaining = list(lines)
    for expected in spec.lines:
        options = [expected.product] if isinstance(expected.product, str) else expected.product
        wanted = [plain_name(option) for option in options]
        match = next(
            (line for line in remaining if line[0] in wanted and line[1] == expected.quantity),
            None,
        )
        if match is None:
            return False
        remaining.remove(match)
    return True


def _fact_of(expectation: Expectation) -> str:
    for value in expectation.model_dump().values():
        if isinstance(value, dict) and "fact" in value:
            return str(value["fact"])
    return "?"
