"""One JSON line per tool call, on stderr. Never the content of the arguments."""

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

logger = logging.getLogger("safe_odoo_mcp.audit")

Outcome = Literal["ok", "error", "rejected"]


class AuditRecord:
    def __init__(self, tool: str) -> None:
        self.tool = tool
        self.outcome: Outcome = "error"
        self.rows: int | None = None

    def ok(self, rows: int) -> None:
        self.outcome = "ok"
        self.rows = rows


@contextmanager
def audited(tool: str) -> Iterator[AuditRecord]:
    record = AuditRecord(tool)
    started = time.monotonic()
    try:
        yield record
    finally:
        logger.info(
            json.dumps(
                {
                    "tool": record.tool,
                    "outcome": record.outcome,
                    "rows": record.rows,
                    "duration_ms": round((time.monotonic() - started) * 1000),
                }
            )
        )
