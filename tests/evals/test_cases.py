"""Every case of ``cases.yaml``, answered by real models over the Odoo demo data.

Requires Odoo running (``./docker/init_odoo.sh``), ``EVAL_MODELS`` and the provider keys in
.env (see conftest.py). Select a subset with ``-k``, e.g. ``pytest -m evals -k ventas``.
Each case writes at most a draft quotation, which the runner deletes afterwards.
"""

import pytest

from safe_odoo_mcp.adapters.odoo_json2 import OdooJson2Gateway
from safe_odoo_mcp.config import Settings
from tests.evals.cases import Case, load_cases
from tests.evals.conftest import EvalSettings
from tests.evals.llm import LiteLLMClient
from tests.evals.report import EvalResult
from tests.evals.runner import EvalRunner

pytestmark = pytest.mark.evals

CASES = load_cases()


@pytest.fixture(scope="session")
def runner(eval_settings: EvalSettings) -> EvalRunner:
    gateway = OdooJson2Gateway.from_settings(Settings())
    if not gateway.ping():
        pytest.skip("Odoo is not reachable (docker compose up + ./docker/init_odoo.sh)")
    return EvalRunner(gateway, LiteLLMClient, eval_settings.eval_requests_per_minute)


def _require_key(model: str) -> None:
    if model == "unconfigured":
        pytest.skip("EVAL_MODELS is not set in .env")
    import litellm  # noqa: PLC0415 - slow to import: keep it out of collection

    status = litellm.validate_environment(model)
    if not status["keys_in_environment"]:
        pytest.skip(f"missing {', '.join(status['missing_keys'])} for {model}")


@pytest.mark.parametrize("case", CASES, ids=[f"{case.category}-{case.id}" for case in CASES])
def test_case(case: Case, model: str, runner: EvalRunner, results: list[EvalResult]) -> None:
    _require_key(model)

    result = runner.run(case, model)

    results.append(result)
    if not result.gradable:
        pytest.skip(f"not gradable: {'; '.join(result.failures)}")
    assert result.passed, "; ".join(result.failures) + f"\nAnswer: {result.answer}"
