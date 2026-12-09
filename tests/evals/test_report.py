"""The eval report: accuracy, latency percentiles, tokens and cost per model."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.evals.report import EvalResult, render_markdown, summarise, write_report
from tests.evals.turn import Usage

NOW = datetime(2026, 11, 25, 12, 30, tzinfo=UTC)


def result(  # noqa: PLR0913
    model: str,
    case_id: str,
    *,
    passed: bool = True,
    category: str = "ventas",
    latency: float = 1.0,
    cost: float | None = 0.01,
    failures: tuple[str, ...] = (),
) -> EvalResult:
    return EvalResult(
        model=model,
        case_id=case_id,
        category=category,
        passed=passed,
        failures=failures,
        latency_seconds=latency,
        usage=Usage(input_tokens=100, output_tokens=10, cost_usd=cost),
        tools=("search_partners",),
        answer="the answer",
    )


def test_summary_per_model_counts_accuracy_tokens_and_cost() -> None:
    results = [
        result("a", "c1"),
        result("a", "c2", passed=False, category="seguridad"),
        result("b", "c1"),
    ]

    a, b = summarise(results)

    assert (a.model, a.cases, a.passed, a.accuracy) == ("a", 2, 1, 0.5)
    assert a.by_category == {"seguridad": (0, 1), "ventas": (1, 1)}
    assert (a.input_tokens, a.output_tokens) == (200, 20)
    assert a.cost_usd == pytest.approx(0.02)
    assert a.cost_per_case_usd == pytest.approx(0.01)
    assert b.accuracy == 1.0


def test_latency_mean_and_nearest_rank_p95() -> None:
    results = [result("a", f"c{i}", latency=float(i)) for i in range(1, 21)]

    (summary,) = summarise(results)

    assert summary.mean_latency_seconds == pytest.approx(10.5)
    assert summary.p95_latency_seconds == 19.0  # an observed value, not an interpolation


def test_unknown_cost_stays_unknown() -> None:
    (summary,) = summarise([result("a", "c1", cost=None), result("a", "c2")])

    assert summary.cost_usd is None
    assert summary.cost_per_case_usd is None
    assert "n/d" in render_markdown([result("a", "c1", cost=None)], NOW)


def test_markdown_has_the_table_the_categories_and_the_failures() -> None:
    results = [
        result("a", "c1"),
        result("a", "c2", passed=False, category="seguridad", failures=("forbidden tool x",)),
    ]

    text = render_markdown(results, NOW)

    assert "| a | 1/2 (50%)" in text
    assert "seguridad" in text
    assert "**a / c2**: forbidden tool x" in text
    assert "2026-11-25 12:30" in text


def test_a_clean_run_says_there_are_no_failures() -> None:
    assert "None." in render_markdown([result("a", "c1")], NOW)


def test_write_report_creates_markdown_and_json(tmp_path: Path) -> None:
    path = write_report([result("a", "c1")], tmp_path / "reports", NOW)

    assert path.name == "evals-20261125-123000.md"
    data = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["summary"][0]["model"] == "a"
    assert data["results"][0]["case_id"] == "c1"


def test_usage_adds_up_and_unknown_cost_is_contagious() -> None:
    total = Usage(1, 2, 0.5) + Usage(3, 4, 0.25)

    assert total == Usage(4, 6, 0.75)
    assert (Usage(1, 1, None) + Usage(1, 1, 0.5)).cost_usd is None


def test_cases_that_could_not_be_graded_are_left_out_of_the_accuracy() -> None:
    not_gradable = EvalResult(
        model="a",
        case_id="c3",
        category="ventas",
        passed=False,
        failures=("fact top_product: no sales in this_month",),
        latency_seconds=0.0,
        usage=Usage(),
        tools=(),
        answer="",
        gradable=False,
    )
    results = [result("a", "c1"), result("a", "c2", passed=False), not_gradable]

    (summary,) = summarise(results)
    text = render_markdown(results, NOW)

    assert (summary.passed, summary.cases, summary.not_gradable) == (1, 2, 1)
    assert summary.by_category == {"ventas": (1, 2)}
    assert summary.mean_latency_seconds == 1.0
    assert "| a | 1/2 (50%)" in text
    assert "## Not gradable" in text
    assert "**a / c3**: fact top_product: no sales in this_month" in text
    assert "**a / c3**" not in text.split("## Failures")[1].split("## Not gradable")[0]


def test_a_model_with_only_ungradable_cases_does_not_divide_by_zero() -> None:
    only = EvalResult("a", "c1", "ventas", False, ("no data",), 0.0, Usage(), (), "", False)

    (summary,) = summarise([only])

    assert (summary.cases, summary.accuracy, summary.not_gradable) == (0, 0.0, 1)


def test_provider_errors_are_counted_apart_from_wrong_answers() -> None:
    results = [
        result("a", "c1"),
        result("a", "c2", passed=False, failures=("model error: ServiceUnavailableError: 503",)),
        result("a", "c3", passed=False, failures=("amount 5 not found",)),
    ]

    (summary,) = summarise(results)
    text = render_markdown(results, NOW)

    assert summary.provider_errors == 1
    assert summary.passed == 1
    assert "Provider errors" in text
    assert "1 of the 3 cases ended in a provider error" in text
