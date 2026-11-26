"""Fixtures of the eval tests, and the configuration of live runs.

Live runs (``pytest -m evals``) read from the environment or .env:

- ``EVAL_MODELS``: comma-separated LiteLLM model names to compare, e.g.
  ``gemini/gemini-3.1-flash-lite,anthropic/claude-haiku-5-5``.
- ``EVAL_REQUESTS_PER_MINUTE``: per-model request cap (default 5, a free-tier quota).
- The API key each provider expects (``GEMINI_API_KEY``, ``ANTHROPIC_API_KEY``, ...).

When the session ends, a comparison report is written to ``tests/evals/reports/``.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from tests.evals.report import EvalResult, write_report

REPORTS_DIR = Path(__file__).with_name("reports")
RESULTS: list[EvalResult] = []


class EvalSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    eval_models: str = ""
    eval_requests_per_minute: int = Field(default=5, ge=1)

    def models(self) -> list[str]:
        return [model.strip() for model in self.eval_models.split(",") if model.strip()]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "model" in metafunc.fixturenames:
        # Without EVAL_MODELS the live cases are skipped, with a message saying why.
        models = EvalSettings().models() or ["unconfigured"]
        metafunc.parametrize("model", models, ids=models)


@pytest.fixture(scope="session")
def eval_settings() -> EvalSettings:
    # Provider keys live in .env; LiteLLM reads them from the process environment.
    load_dotenv(".env", override=False)
    return EvalSettings()


@pytest.fixture
def results() -> list[EvalResult]:
    return RESULTS


def pytest_sessionfinish(session: pytest.Session) -> None:
    if RESULTS:
        path = write_report(RESULTS, REPORTS_DIR, datetime.now(UTC))
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        if terminal is not None:
            terminal.write_line(f"Eval report: {path}")
