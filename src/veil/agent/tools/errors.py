"""Errors shared by the telemetry tools."""

from __future__ import annotations

from pydantic import ValidationError

from veil.domain.tool_errors import ToolError, ToolErrorKind
from veil.domain.visibility import safe_error_message


def invalid_input(exc: ValidationError) -> ToolError:
    return ToolError.of(ToolErrorKind.INVALID_INPUT, str(exc))


def safe_error(error: ToolError, query: str, note: str = "") -> ToolError:
    message = safe_error_message(error.message, query)
    if note and "parse error" in message:
        message = f"{message[:800]} {note}"
    return ToolError.of(error.kind, message, retryable=error.retryable)
