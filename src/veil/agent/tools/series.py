"""Prometheus and Loki series, reduced to one shared time grid."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from veil.domain.k8s import clip
from veil.domain.telemetry import MAX_ATTRIBUTE_TEXT, MAX_POINTS, Series, SeriesTable
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.domain.visibility import mentions_hidden
from veil.ports.cluster_reader import JsonObject


@dataclass(frozen=True)
class ParsedSeries:
    table: SeriesTable
    total: int


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="milliseconds")


def compact(value: str) -> str:
    """Ten significant digits: enough for counters and epoch seconds, without float noise."""
    number = float(value)
    return format(number, ".10g") if math.isfinite(number) else value


def _samples(raw: JsonObject) -> list[Any]:
    if "histogram" in raw or "histograms" in raw:
        raise ToolFailure(
            ToolError.of(
                ToolErrorKind.INVALID_INPUT,
                "the query returns native histograms: wrap it in histogram_quantile(), "
                "histogram_count() or histogram_sum()",
            )
        )
    return list(raw["values"]) if "values" in raw else [raw["value"]]


def parse_series(data: JsonObject, max_series: int, step: int | None) -> ParsedSeries:
    """Visible series of a matrix, vector or scalar; ``step`` is None for instant queries."""
    kind, result = data.get("resultType"), data.get("result") or []
    if kind == "scalar":
        result = [{"metric": {}, "value": result}]
    elif kind == "string" or (kind == "matrix" and step is None):
        raise ToolFailure(
            ToolError.of(
                ToolErrorKind.INVALID_INPUT,
                "an instant query must return numbers at one time: wrap range selectors in a "
                "function such as rate()",
            )
        )
    visible = [r for r in result if not mentions_hidden(r.get("metric", {}))]
    kept = [(r.get("metric", {}), _samples(r)) for r in visible[:max_series]]
    times = [float(t) for _, samples in kept for t, _ in samples]
    if not times:
        return ParsedSeries(SeriesTable(step_seconds=step), len(visible))
    first = min(times)
    if step is not None:  # never more than MAX_POINTS, keeping the newest
        first = max(first, max(times) - (MAX_POINTS - 1) * step)
    size = 1 if step is None else round((max(times) - first) / step) + 1
    series = []
    for labels, samples in kept:
        values: list[str | None] = [None] * size
        for t, value in samples:
            index = 0 if step is None else round((float(t) - first) / step)
            if index >= 0:
                values[index] = compact(value)
        clipped = {k: clip(str(v), MAX_ATTRIBUTE_TEXT) for k, v in labels.items()}
        series.append(Series(labels=clipped, values=values))
    return ParsedSeries(
        SeriesTable(first_time=iso(first), step_seconds=step, series=series), len(visible)
    )
