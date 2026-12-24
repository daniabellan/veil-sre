"""query_logs: the namespace is enforced, lines are capped and flagd stays hidden."""

from __future__ import annotations

from typing import Any

import pytest
from fakes import FakeTelemetry, clock

from veil.agent.tools.logs import QueryLogsTool, scope_to_shop
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure

NS = 'k8s_namespace_name="shop"'


@pytest.mark.parametrize(
    ("query", "scoped"),
    [
        ('{a="b"}', f'{{{NS}, a="b"}}'),
        ("{ }", f"{{{NS} }}"),
        (
            'sum(rate({a="b"}[1m])) / sum(rate({c="d"}[1m]))',
            f'sum(rate({{{NS}, a="b"}}[1m])) / sum(rate({{{NS}, c="d"}}[1m]))',
        ),
        ('{a="{"} |= "{x}"', f'{{{NS}, a="{{"}} |= "{{x}}"'),
        ('{a="b"} | line_format `{{.x}}`', f'{{{NS}, a="b"}} | line_format `{{{{.x}}}}`'),
        (r'{a="\"{"} |= "\\"', rf'{{{NS}, a="\"{{"}} |= "\\"'),
        # Raw strings have no escapes: this one ends at the second backtick.
        ('{a="b"} |= `\\` or {c="d"}', f'{{{NS}, a="b"}} |= `\\` or {{{NS}, c="d"}}'),
    ],
)
def test_every_selector_gets_the_namespace(query: str, scoped: str) -> None:
    assert scope_to_shop(query) == scoped


@pytest.mark.parametrize(
    "query",
    [
        '{a="b"} # "\n or {k8s_namespace_name="observability"}',
        '/* " */ {a="b"} /* " */',
        '{a="b"} // "',
        "{a='b'}",
        '{a="b',
        "{a=`b",
        '{a="b\n"} {c="d"}',
        '{a="b\\',
        '{a="b\\\n"}',
    ],
)
def test_syntax_that_could_hide_a_selector_is_refused(query: str) -> None:
    with pytest.raises(ToolFailure) as caught:
        scope_to_shop(query)
    assert caught.value.error.kind is ToolErrorKind.INVALID_INPUT


def streams(*entries: tuple[dict[str, str], int, str]) -> dict[str, Any]:
    result = [{"stream": labels, "values": [[str(t), text]]} for labels, t, text in entries]
    return {"resultType": "streams", "result": result}


def ask(reply: Any, **arguments: Any) -> Any:
    return QueryLogsTool(FakeTelemetry(reply), clock).call({"query": "{}", **arguments})


CART = {
    "service_name": "cart",
    "k8s_pod_name": "cart-1",
    "detected_level": "error",
    "trace_id": "ab",
}


def test_lines_are_merged_newest_first() -> None:
    result = ask(streams((CART, 10**9, "old"), ({"service_name": "ad"}, 2 * 10**9, "new")))
    assert [line.text for line in result.lines] == ["new", "old"]
    old = result.lines[1]
    assert (old.service, old.pod, old.level, old.trace_id) == ("cart", "cart-1", "error", "ab")
    assert old.time == "1970-01-01T00:00:01.000+00:00"


def test_long_lines_are_cut_with_a_mark() -> None:
    (line,) = ask(streams((CART, 1, "x" * 900))).lines
    assert len(line.text) == 500
    assert line.text.endswith("...[truncated]")


def test_one_extra_line_is_asked_for_to_detect_truncation() -> None:
    telemetry = FakeTelemetry(streams(*[(CART, i, str(i)) for i in range(3)]))
    result = QueryLogsTool(telemetry, clock).call({"query": "{}", "max_lines": 2})
    assert telemetry.calls[0][2] == 3
    assert (len(result.lines), result.truncated) == (2, True)
    assert ask(streams((CART, 1, "a"), (CART, 2, "b")), max_lines=2).truncated is False


@pytest.mark.parametrize(
    ("labels", "text"),
    [
        (CART, "connected to flagd:8013"),
        (CART, 'feature_flag_key="x"'),
        (CART, "GET /flagservice/x 200"),
        (CART, "extra messages for overload simulation"),
        (CART, "Consumer delayed: sleeping 1000ms"),
        ({"service_name": "flagd"}, "ready"),
        ({**CART, "k8s_container_name": "wait-for-flagd"}, "waiting"),
        ({**CART, "url": "http://flagd/ofrep"}, "request"),
    ],
)
def test_leaks_in_text_or_metadata_read_like_no_data(labels: dict[str, str], text: str) -> None:
    assert ask(streams((labels, 1, text))) == ask(streams())


def test_metric_queries_return_series_without_hidden_ones() -> None:
    result = ask(
        {
            "resultType": "matrix",
            "result": [
                {"metric": {"service_name": "cart"}, "values": [[60, "2"]]},
                {"metric": {"service_name": "flagd"}, "values": [[60, "2"]]},
            ],
        }
    )
    assert [s.labels for s in result.series] == [{"service_name": "cart"}]
    assert (result.total, result.lines) == (1, [])


def test_syntax_errors_explain_the_shifted_positions() -> None:
    error = ToolError.of(ToolErrorKind.INVALID_INPUT, "parse error at line 1, col 40")
    result = QueryLogsTool(FakeTelemetry(error=error), clock).call({"query": "{a="})
    assert result.error is not None
    assert "col 40" in result.error.message
    assert NS in result.error.message


def test_the_range_is_capped_at_six_hours() -> None:
    result = ask(streams(), lookback_minutes=361)
    assert result.error.kind is ToolErrorKind.INVALID_INPUT


def test_a_line_from_another_namespace_is_dropped() -> None:
    labels = {"service_name": "loki", "k8s_namespace_name": "observability"}
    assert ask(streams((labels, 1, "x"))) == ask(streams())


@pytest.mark.parametrize("max_lines", [1, 2, 3, 4])
def test_hidden_lines_do_not_show_in_total_or_truncated(max_lines: int) -> None:
    shown = [(CART, 10 - i, f"line {i}") for i in range(3)]
    hidden = [(CART, 100 + i, "flagd") for i in range(6)]
    with_hidden = ask(streams(*hidden, *shown), max_lines=max_lines)
    assert with_hidden == ask(streams(*shown), max_lines=max_lines)
    assert with_hidden.truncated is (max_lines < 3)
