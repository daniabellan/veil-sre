"""search_traces and get_trace: summaries, limits and hiding flagd's spans."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from fakes import FakeTelemetry, clock

from veil.agent.tools.traces import GetTraceTool, SearchTracesTool
from veil.domain.tool_errors import ToolError, ToolErrorKind

MS = 1_000_000


def found(trace_id: str = "ab", **extra: Any) -> dict[str, Any]:
    return {
        "traceID": trace_id,
        "rootServiceName": "frontend",
        "rootTraceName": "GET /",
        "startTimeUnixNano": str(10**9),
        "durationMs": 28,
        **extra,
    }


def search(traces: list[Any], **arguments: Any) -> Any:
    return SearchTracesTool(FakeTelemetry(traces), clock).call({"query": "{}", **arguments})


def test_search_returns_summaries_with_full_length_ids() -> None:
    (trace,) = search([found("ab")]).traces
    assert trace.trace_id == "ab".zfill(32)
    assert (trace.root_service, trace.duration_ms) == ("frontend", 28)


def test_search_detects_truncation() -> None:
    result = search([found(str(i)) for i in range(3)], max_traces=2)
    assert (len(result.traces), result.truncated) == (2, True)
    assert search([found("1"), found("2")], max_traces=2).truncated is False


def test_search_drops_traces_that_matched_on_a_hidden_attribute() -> None:
    attributes = [{"key": "server.address", "value": {"stringValue": "flagd"}}]
    leak = found(spanSets=[{"spans": [{"spanID": "1", "attributes": attributes}]}])
    assert search([leak]) == search([])


def attribute(key: str, value: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": value}}


def span(n: int, parent: int = 0, start: int = 0, ms: int = 1, **extra: Any) -> dict[str, Any]:
    def encode(i: int) -> str:
        return base64.b64encode(i.to_bytes(8, "big")).decode()

    return {
        "spanId": encode(n),
        **({"parentSpanId": encode(parent)} if parent else {}),
        "name": f"span-{n}",
        "kind": "SPAN_KIND_CLIENT",
        "startTimeUnixNano": str(10**9 + start * MS),
        "endTimeUnixNano": str(10**9 + (start + ms) * MS),
        **extra,
    }


def trace(*spans: dict[str, Any], service: str = "cart") -> dict[str, Any]:
    resource = {"attributes": [attribute("service.name", service), attribute("k8s.pod.name", "p")]}
    return {"resourceSpans": [{"resource": resource, "scopeSpans": [{"spans": list(spans)}]}]}


def get(document: Any, **arguments: Any) -> Any:
    return GetTraceTool(FakeTelemetry(document)).call({"trace_id": "ab", **arguments})


def test_spans_are_summarised() -> None:
    error = {"code": "STATUS_CODE_ERROR", "message": "boom"}
    event = {
        "name": "exception",
        "timeUnixNano": str(10**9 + 6 * MS),
        "attributes": [attribute("exception.type", "IOError")],
    }
    child = span(
        2, 1, start=5, ms=3, status=error, events=[event], attributes=[attribute("k", "v")]
    )
    result = get(trace(child, span(1, ms=10)))
    root, second = result.spans
    assert (result.duration_ms, result.total, result.truncated) == (10, 2, False)
    assert (root.span_id, root.parent_id, root.status) == ("0" * 15 + "1", None, "unset")
    assert (second.parent_id, second.offset_ms, second.duration_ms) == (root.span_id, 5, 3)
    assert (second.service, second.pod, second.kind) == ("cart", "p", "client")
    assert (second.status, second.status_message) == ("error", "boom")
    assert second.attributes == {"k": "v"}
    assert (second.events[0].offset_ms, second.events[0].attributes) == (
        6,
        {"exception.type": "IOError"},
    )


def test_errors_then_slowest_survive_truncation_in_start_order() -> None:
    spans = [
        span(1, ms=5),
        span(2, start=1, ms=1),
        span(3, start=2, ms=9),
        span(4, start=3, ms=1, status={"code": 2}),
    ]
    result = get(trace(*spans), max_spans=2)
    assert [s.name for s in result.spans] == ["span-3", "span-4"]
    assert (result.total, result.truncated) == (4, True)


def test_attribute_types_and_limits() -> None:
    attributes = [
        {"key": "int", "value": {"intValue": "3"}},
        {"key": "bool", "value": {"boolValue": True}},
        {"key": "list", "value": {"arrayValue": {"values": [{"stringValue": "a"}]}}},
        attribute("long", "x" * 500),
        *[attribute(f"k{i}", "v") for i in range(40)],
    ]
    (only,) = get(trace(span(1, attributes=attributes))).spans
    assert (only.attributes["int"], only.attributes["bool"]) == ("3", "true")
    assert only.attributes["list"] == "[a]"
    assert only.attributes["long"].endswith("...[truncated]")
    assert only.attributes["..."].startswith("14 more")


HIDDEN: list[dict[str, Any]] = [
    {"name": "flagd.evaluation.v2.Service/ResolveBoolean"},
    {"attributes": [attribute("server.address", "flagd")]},
    {"attributes": [attribute("url.full", "http://x/ofrep/v1")]},
    {"attributes": [attribute("feature_flag.key", "x")]},
    {"status": {"code": 2, "message": "cannot reach flagd"}},
]


@pytest.mark.parametrize("leak", HIDDEN)
def test_a_hidden_span_leaves_no_trace(leak: dict[str, Any]) -> None:
    # Its child hangs from the nearest visible ancestor, and it does not stretch the timing.
    hidden = {**span(2, 1, start=1, ms=50), **leak}
    result = get(trace(span(1, ms=10), hidden, span(3, 2, start=2)))
    assert [s.name for s in result.spans] == ["span-1", "span-3"]
    assert result.spans[1].parent_id == result.spans[0].span_id
    assert (result.total, result.duration_ms) == (2, 10)


def test_hidden_events_are_removed_but_the_span_stays() -> None:
    events = [
        {"name": "feature_flag.evaluation"},
        {"name": "log", "attributes": [attribute("message", "flagd says x")]},
        {"name": "retry"},
    ]
    (only,) = get(trace(span(1, events=events))).spans
    assert [e.name for e in only.events] == ["retry"]


@pytest.mark.parametrize(
    "document",
    [trace(span(1), service="flagd"), trace({**span(1), "name": "router flagservice egress"})],
)
def test_a_fully_hidden_trace_gets_the_reply_of_a_missing_one(document: Any) -> None:
    missing = get({})
    assert missing.error.kind is ToolErrorKind.NOT_FOUND
    assert get(document) == missing
    not_found = ToolError.of(ToolErrorKind.NOT_FOUND, "HTTP 404")
    assert GetTraceTool(FakeTelemetry(error=not_found)).call({"trace_id": "ab"}) == missing


@pytest.mark.parametrize("trace_id", ["../flush", "", "xyz", "a" * 33])
def test_bad_trace_ids_never_reach_the_backend(trace_id: str) -> None:
    telemetry = FakeTelemetry({})
    result = GetTraceTool(telemetry).call({"trace_id": trace_id})
    assert result.error is not None
    assert result.error.kind is ToolErrorKind.INVALID_INPUT
    assert telemetry.calls == []


@pytest.mark.parametrize("max_traces", [1, 2, 3])
def test_hidden_traces_do_not_show_in_total_or_truncated(max_traces: int) -> None:
    shown = [found(str(i)) for i in range(2)]
    hidden = [found(f"a{i}", rootServiceName="flagd") for i in range(6)]
    assert search([*hidden, *shown], max_traces=max_traces) == search(shown, max_traces=max_traces)


def test_events_left_out_are_counted_without_the_hidden_ones() -> None:
    events = [{"name": "feature_flag"}, *[{"name": f"e{i}"} for i in range(9)]]
    (only,) = get(trace(span(1, events=events))).spans
    assert [e.name for e in only.events] == ["e0", "e1", "e2", "e3", "e4"]
    assert only.events_dropped == 4


def test_a_cycle_of_hidden_spans_does_not_give_away_an_id() -> None:
    hidden = {"name": "flagd"}
    result = get(trace(span(1, 2), {**span(2, 3), **hidden}, {**span(3, 2), **hidden}))
    assert [(s.name, s.parent_id) for s in result.spans] == [("span-1", None)]
