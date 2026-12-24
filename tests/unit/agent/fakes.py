"""In-memory TelemetryReader for the tools' unit tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from veil.domain.telemetry import Window
from veil.domain.tool_errors import ToolError, ToolFailure
from veil.ports.cluster_reader import JsonObject

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)


def clock() -> datetime:
    return NOW


class FakeTelemetry:
    def __init__(self, reply: Any = None, error: ToolError | None = None) -> None:
        self.reply, self.error = reply, error
        self.calls: list[tuple[Any, ...]] = []

    def _answer(self, *call: Any) -> Any:
        self.calls.append(call)
        if self.error is not None:
            raise ToolFailure(self.error)
        return self.reply

    def metrics_range(self, promql: str, window: Window) -> JsonObject:
        return dict(self._answer("range", promql, window))

    def metrics_instant(self, promql: str, at: datetime) -> JsonObject:
        return dict(self._answer("instant", promql, at))

    def logs_range(self, logql: str, window: Window, limit: int) -> JsonObject:
        """Like Loki, at most ``limit`` lines. The fakes list them newest first."""
        reply = dict(self._answer(logql, window, limit))
        if reply["resultType"] == "streams":
            reply["result"] = reply["result"][:limit]  # one line per stream in the fakes
        return reply

    def search_traces(self, traceql: str, window: Window, limit: int) -> list[JsonObject]:
        return list(self._answer(traceql, window, limit))[:limit]

    def trace(self, trace_id: str) -> JsonObject:
        return dict(self._answer(trace_id))
