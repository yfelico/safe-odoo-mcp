"""Validate a tool's structured output against its declared outputSchema, formats included."""

from datetime import date, datetime

from jsonschema import Draft202012Validator, FormatChecker


def strict_format_checker() -> FormatChecker:
    # Without the optional rfc3339-validator package jsonschema skips "date-time"
    # silently; these checks follow RFC 3339, which requires the offset.
    checker = FormatChecker()

    @checker.checks("date-time", raises=ValueError)
    def is_date_time(value: object) -> bool:
        return not isinstance(value, str) or (
            "T" in value and datetime.fromisoformat(value).tzinfo is not None
        )

    @checker.checks("date", raises=ValueError)
    def is_date(value: object) -> bool:
        return not isinstance(value, str) or date.fromisoformat(value).isoformat() == value

    return checker


def schema_errors(schema: dict[str, object] | None, data: object) -> list[str]:
    """Every way ``data`` breaks ``schema``; a missing schema is itself an error."""
    if schema is None:
        return ["the tool declares no outputSchema"]
    validator = Draft202012Validator(schema, format_checker=strict_format_checker())
    return [f"{list(e.absolute_path)}: {e.message}" for e in validator.iter_errors(data)]
