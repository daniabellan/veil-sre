"""The query_metrics tool: PromQL, over a range or at one instant."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from veil.agent.tools.errors import invalid_input, safe_error
from veil.agent.tools.series import parse_series
from veil.domain.telemetry import QueryMetricsInput, QueryMetricsResult
from veil.domain.tool_errors import ToolFailure
from veil.ports.telemetry_reader import MetricsReader

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


class QueryMetricsTool:
    def __init__(self, metrics: MetricsReader, clock: Clock = utc_now) -> None:
        self._metrics = metrics
        self._clock = clock

    def call(self, arguments: dict[str, Any]) -> QueryMetricsResult:
        try:
            request = QueryMetricsInput.model_validate(arguments)
        except ValidationError as exc:
            return QueryMetricsResult(error=invalid_input(exc))
        return self.run(request)

    def run(self, request: QueryMetricsInput) -> QueryMetricsResult:
        window = request.window(self._clock())
        try:
            if request.mode == "instant":
                data, step = self._metrics.metrics_instant(request.query, window.end), None
            else:
                data, step = self._metrics.metrics_range(request.query, window), window.step
            parsed = parse_series(data, request.max_series, step)
        except ToolFailure as failure:
            return QueryMetricsResult(error=safe_error(failure.error, request.query))
        return QueryMetricsResult(
            **dict(parsed.table),
            total=parsed.total,
            truncated=parsed.total > len(parsed.table.series),
        )
