"""The eval clock must agree with the server's: both use the machine's local date."""

from datetime import date

from tests.evals.runner import today


def test_today_is_the_local_date_the_server_uses() -> None:
    assert today() == date.today()
