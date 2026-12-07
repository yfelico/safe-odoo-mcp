import os
import subprocess
import sys
from pathlib import Path

from tests.evals.env import load_provider_keys

ROOT = Path(__file__).resolve().parents[2]


def _dotenv(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text(
        "GEMINI_API_KEY=gemini-key\n"
        "EVAL_MODELS=gemini/model\n"
        "ODOO_URL=http://localhost:8019\n"
        "ODOO_DB=demo\n"
        "ODOO_API_KEY=odoo19-key\n"
        "ODOO_MCP_WRITE_MODE=elicitation\n",
        encoding="utf-8",
    )
    return path


def test_provider_keys_are_loaded(tmp_path: Path) -> None:
    environ: dict[str, str] = {}

    load_provider_keys(_dotenv(tmp_path), environ)

    assert environ["GEMINI_API_KEY"] == "gemini-key"
    assert environ["EVAL_MODELS"] == "gemini/model"


def test_odoo_settings_are_left_to_the_selected_env_file(tmp_path: Path) -> None:
    # They would override ODOO_MCP_ENV_FILE, and the evals would run against another Odoo.
    environ: dict[str, str] = {}

    load_provider_keys(_dotenv(tmp_path), environ)

    assert not [name for name in environ if name.startswith("ODOO_")]


def test_the_process_environment_wins(tmp_path: Path) -> None:
    environ = {"GEMINI_API_KEY": "from-shell"}

    load_provider_keys(_dotenv(tmp_path), environ)

    assert environ["GEMINI_API_KEY"] == "from-shell"


def test_importing_litellm_after_the_conftest_loads_no_odoo_settings(tmp_path: Path) -> None:
    # LiteLLM exports the whole .env of the working directory when it is imported.
    _dotenv(tmp_path)
    code = (
        "import os, tests.evals.conftest, litellm; "
        "print(sorted(n for n in os.environ if n.startswith('ODOO_')))"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ODOO_", "LITELLM_"))}
    env["PYTHONPATH"] = str(ROOT)

    result = subprocess.run(  # noqa: S603 - fixed code, run with the current interpreter
        [sys.executable, "-c", code],
        check=False,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_a_missing_file_loads_nothing(tmp_path: Path) -> None:
    environ: dict[str, str] = {}

    load_provider_keys(tmp_path / "missing.env", environ)

    assert environ == {}
