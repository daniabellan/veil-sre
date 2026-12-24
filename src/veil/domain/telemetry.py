"""Contracts of the telemetry tools: query_metrics, query_logs, search_traces and get_trace.

Results are compact on purpose: they go into a model's context. Series share one time grid
instead of repeating a timestamp per point, and spans keep offsets from the trace's start.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from veil.domain.tool_errors import ToolError

MAX_QUERY = 4000
DEFAULT_LOOKBACK_MIN = 30
MAX_METRICS_LOOKBACK_MIN = 24 * 60
MAX_LOOKBACK_MIN = 6 * 60  # logs and trace search

DEFAULT_SERIES, MAX_SERIES = 20, 50
MAX_POINTS = 60
MIN_STEP_S = 15
DEFAULT_LINES, MAX_LINES = 50, 200
DEFAULT_TRACES, MAX_TRACES = 20, 50
DEFAULT_SPANS, MAX_SPANS = 100, 200
MAX_ATTRIBUTES = 30
MAX_ATTRIBUTE_TEXT = 200
MAX_SPAN_EVENTS = 5

TRACE_ID = r"^[0-9a-fA-F]{1,32}$"
MetricsMode = Literal["range", "instant"]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Window(_Frozen):
    """A resolved time range, in UTC."""

    start: datetime
    end: datetime

    @property
    def seconds(self) -> int:
        return int((self.end - self.start).total_seconds())

    @property
    def step(self) -> int:
        """Seconds between points so that a series never exceeds MAX_POINTS.

        Two points are spare: one for the inclusive end and one for backends that align the
        range to multiples of the step.
        """
        return max(MIN_STEP_S, -(-self.seconds // (MAX_POINTS - 2)))


class _WindowInput(_Frozen):
    end: AwareDatetime | None = None
    lookback_minutes: int = Field(default=DEFAULT_LOOKBACK_MIN, ge=1, le=MAX_LOOKBACK_MIN)

    def window(self, now: datetime) -> Window:
        end = (self.end or now).astimezone(UTC)
        return Window(start=end - timedelta(minutes=self.lookback_minutes), end=end)


class QueryMetricsInput(_WindowInput):
    query: str = Field(min_length=1, max_length=MAX_QUERY)
    mode: MetricsMode = "range"
    lookback_minutes: int = Field(default=DEFAULT_LOOKBACK_MIN, ge=1, le=MAX_METRICS_LOOKBACK_MIN)
    max_series: int = Field(default=DEFAULT_SERIES, ge=1, le=MAX_SERIES)


class QueryLogsInput(_WindowInput):
    query: str = Field(min_length=1, max_length=MAX_QUERY)
    max_lines: int = Field(default=DEFAULT_LINES, ge=1, le=MAX_LINES)
    max_series: int = Field(default=DEFAULT_SERIES, ge=1, le=MAX_SERIES)


class SearchTracesInput(_WindowInput):
    query: str = Field(min_length=1, max_length=MAX_QUERY)
    max_traces: int = Field(default=DEFAULT_TRACES, ge=1, le=MAX_TRACES)


class GetTraceInput(_Frozen):
    trace_id: str = Field(pattern=TRACE_ID)
    max_spans: int = Field(default=DEFAULT_SPANS, ge=1, le=MAX_SPANS)


class Series(_Frozen):
    labels: dict[str, str]
    values: list[str | None] = Field(
        description="Value at first_time + i * step_seconds; null where there is no sample."
    )


class SeriesTable(_Frozen):
    """Series over one shared time grid."""

    first_time: str | None = Field(default=None, description="Time of each series' first value.")
    step_seconds: int | None = Field(default=None, description="Null for instant queries.")
    series: list[Series] = []


class QueryMetricsResult(SeriesTable):
    total: int = Field(default=0, description="Matching series before max_series was applied.")
    truncated: bool = Field(default=False, description="True if total > returned series.")
    error: ToolError | None = None


class LogLine(_Frozen):
    time: str
    service: str | None = None
    pod: str | None = None
    level: str | None = None
    trace_id: str | None = None
    text: str


class QueryLogsResult(SeriesTable):
    lines: list[LogLine] = Field(default=[], description="Newest first; for log queries.")
    total: int = Field(
        default=0,
        description="Lines or series found. For lines, a lower bound when truncated is true.",
    )
    truncated: bool = Field(default=False, description="True if there are more results.")
    error: ToolError | None = None


class TraceSummary(_Frozen):
    trace_id: str
    root_service: str | None = None
    root_name: str | None = None
    start: str
    duration_ms: int


class SearchTracesResult(_Frozen):
    traces: list[TraceSummary] = []
    total: int = Field(default=0, description="Traces found; a lower bound when truncated is true.")
    truncated: bool = Field(default=False, description="True if there are more traces.")
    error: ToolError | None = None


class SpanEvent(_Frozen):
    name: str
    offset_ms: float
    attributes: dict[str, str] = {}


class SpanSummary(_Frozen):
    span_id: str
    parent_id: str | None = None
    service: str | None = None
    pod: str | None = None
    name: str
    kind: str | None = None
    offset_ms: float = Field(description="Start, in ms since the start of the trace.")
    duration_ms: float
    status: Literal["unset", "ok", "error"] = "unset"
    status_message: str | None = None
    attributes: dict[str, str] = {}
    events: list[SpanEvent] = []
    events_dropped: int = Field(default=0, description="Later events left out of `events`.")


class GetTraceResult(_Frozen):
    trace_id: str
    start: str | None = None
    duration_ms: float | None = None
    spans: list[SpanSummary] = Field(
        default=[],
        description="By start time. When truncated: errors first, then the slowest, were kept.",
    )
    total: int = Field(default=0, description="Spans in the trace before max_spans was applied.")
    truncated: bool = Field(default=False, description="True if total > returned spans.")
    error: ToolError | None = None
