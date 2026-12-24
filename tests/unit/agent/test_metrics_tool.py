"""query_metrics: time grid, limits, hiding flagd and structured errors."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fakes import NOW, FakeTelemetry, clock

from veil.agent.tools.metrics import QueryMetricsTool
from veil.domain.telemetry import MAX_POINTS, QueryMetricsInput
from veil.domain.tool_errors import ToolError, ToolErrorKind


def matrix(*series: tuple[dict[str, str], list[tuple[float, str]]]) -> dict[str, Any]:
    result = [{"metric": m, "values": [list(v) for v in values]} for m, values in series]
    return {"resultType": "matrix", "result": result}


def ask(reply: Any, **arguments: Any) -> Any:
    return QueryMetricsTool(FakeTelemetry(reply), clock).call({"query": "up", **arguments})


def test_series_share_one_grid_with_gaps_marked() -> None:
    # The default 30 min range has a 32 s step.
    result = ask(
        matrix(
            ({"job": "a"}, [(1000, "1"), (1032, "2"), (1064, "3")]), ({"job": "b"}, [(1064, "9")])
        )
    )
    assert result.error is None
    assert (result.first_time, result.step_seconds) == ("1970-01-01T00:16:40.000+00:00", 32)
    assert [s.values for s in result.series] == [["1", "2", "3"], [None, None, "9"]]


@pytest.mark.parametrize("minutes", [1, 7, 30, 61, 360, 1440])
def test_any_range_fits_in_the_point_limit(minutes: int) -> None:
    window = QueryMetricsInput(query="up", lookback_minutes=minutes).window(NOW)
    assert window.step >= 15
    assert window.seconds // window.step + 2 <= MAX_POINTS


def test_extra_points_are_cut_keeping_the_newest() -> None:
    result = ask(matrix(({}, [(i * 32, str(i)) for i in range(100)])))
    assert len(result.series[0].values) == MAX_POINTS
    assert result.series[0].values[-1] == "99"


def test_values_are_shortened_without_losing_large_counters() -> None:
    values = ["0.36666666666666664", "1798054549", "NaN", "+Inf"]
    result = ask(matrix(({}, [(i * 32, v) for i, v in enumerate(values)])))
    assert result.series[0].values == ["0.3666666667", "1798054549", "NaN", "+Inf"]


def test_max_series_truncates_and_says_so() -> None:
    result = ask(matrix(*[({"i": str(i)}, [(0.0, "1")]) for i in range(5)]), max_series=2)
    assert (len(result.series), result.total, result.truncated) == (2, 5, True)


def test_instant_mode_reads_vectors_and_scalars() -> None:
    vector = {"resultType": "vector", "result": [{"metric": {"job": "a"}, "value": [1000, "1"]}]}
    result = ask(vector, mode="instant")
    assert (result.series[0].values, result.step_seconds) == (["1"], None)
    scalar = {"resultType": "scalar", "result": [1000, "3"]}
    assert ask(scalar, mode="instant").series[0].values == ["3"]


@pytest.mark.parametrize(
    "reply",
    [
        {"resultType": "matrix", "result": [{"metric": {}, "values": [[1, "1"]]}]},
        {"resultType": "string", "result": [1, "x"]},
        {"resultType": "vector", "result": [{"metric": {}, "histogram": [1, {}]}]},
    ],
)
def test_unsupported_instant_results_are_invalid_input(reply: Any) -> None:
    assert ask(reply, mode="instant").error.kind is ToolErrorKind.INVALID_INPUT


def test_hidden_series_are_dropped_and_not_counted() -> None:
    hidden = [
        ({"pod": "flagd-1"}, [(0.0, "1")]),
        ({"server_address": "FlagD"}, [(0.0, "1")]),
        ({"feature_flag_key": "x"}, [(0.0, "1")]),
        ({"__name__": "feature_flag_total"}, [(0.0, "1")]),
        ({"container": "wait-for-flagd", "pod": "cart-1"}, [(0.0, "1")]),
    ]
    result = ask(matrix(*hidden, ({"pod": "cart-1"}, [(0.0, "1")])))
    assert [s.labels for s in result.series] == [{"pod": "cart-1"}]
    assert (result.total, result.truncated) == (1, False)


def test_only_hidden_series_reads_like_no_data() -> None:
    assert ask(matrix(({"pod": "flagd-1"}, [(0, "1")]))) == ask(matrix())


def test_a_query_naming_flagd_is_sent_unchanged() -> None:
    telemetry = FakeTelemetry(matrix())
    query = 'absent(up{pod="flagd"})'
    QueryMetricsTool(telemetry, clock).call({"query": query, "lookback_minutes": 10})
    ((mode, sent, window),) = telemetry.calls
    assert (mode, sent) == ("range", query)
    assert (window.end, window.start) == (NOW, NOW - timedelta(minutes=10))


@pytest.mark.parametrize(
    "arguments",
    [
        {"query": ""},
        {"query": "x" * 5000},
        {"lookback_minutes": 1441},
        {"max_series": 51},
        {"end": "2026-01-01T00:00:00"},  # no time zone
        {"mode": "labels"},
        {"path": "/api/v1/status/config"},
    ],
)
def test_bad_arguments_never_reach_the_backend(arguments: dict[str, Any]) -> None:
    telemetry = FakeTelemetry(matrix())
    result = QueryMetricsTool(telemetry, clock).call({"query": "up", **arguments})
    assert result.error is not None
    assert result.error.kind is ToolErrorKind.INVALID_INPUT
    assert telemetry.calls == []


def test_backend_errors_keep_their_kind_and_are_filtered() -> None:
    error = ToolError.of(ToolErrorKind.TIMEOUT, "slow series flagd-1")
    result = QueryMetricsTool(FakeTelemetry(error=error), clock).call({"query": "up"})
    assert result.error is not None
    assert (result.error.kind, result.error.retryable) == (ToolErrorKind.TIMEOUT, True)
    assert "flagd" not in result.error.message
