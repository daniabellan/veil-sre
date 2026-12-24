"""Structured errors returned by agent tools, so the agent loop can decide how to recover."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ToolErrorKind(StrEnum):
    INVALID_INPUT = "invalid_input"  # fix the arguments and retry
    NOT_FOUND = "not_found"  # the object does not exist, or is not visible to the agent
    FORBIDDEN = "forbidden"  # outside the agent's permissions; retrying will not help
    UNAUTHENTICATED = "unauthenticated"  # the agent's credentials are missing or expired
    TIMEOUT = "timeout"  # the backend was too slow; a narrower query may work
    BACKEND_ERROR = "backend_error"  # the backend failed; retrying later may work


_RETRYABLE = {ToolErrorKind.TIMEOUT, ToolErrorKind.BACKEND_ERROR}


class ToolError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ToolErrorKind
    message: str = Field(max_length=1000)
    retryable: bool

    @classmethod
    def of(cls, kind: ToolErrorKind, message: str, *, retryable: bool | None = None) -> ToolError:
        """An error whose retryable flag follows its kind unless stated."""
        if retryable is None:
            retryable = kind in _RETRYABLE
        return cls(kind=kind, message=message[:1000], retryable=retryable)


class ToolFailure(Exception):
    """Raised by adapters; tools turn it into a ToolError in their result."""

    def __init__(self, error: ToolError) -> None:
        super().__init__(error.message)
        self.error = error
