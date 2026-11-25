"""Write policy: how a controlled write gets the user's go-ahead. Pure Python."""

from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Literal


class WriteMode(StrEnum):
    OFF = "off"
    ELICITATION = "elicitation"
    CLIENT = "client"


# "unsupported": the client cannot ask the user, which must never be read as a yes.
Confirmation = Literal["accepted", "declined", "unsupported"]
Confirmer = Callable[[str], Awaitable[Confirmation]]


class WriteRejectedError(Exception):
    """The write was not performed because the user (or the client) did not confirm it."""
