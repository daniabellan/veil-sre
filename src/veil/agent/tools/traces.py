"""The search_traces (TraceQL) and get_trace tools."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from veil.agent.tools.errors import invalid_input, safe_error
from veil.agent.tools.metrics import Clock, utc_now
from veil.agent.tools.series import iso
from veil.agent.tools.visible import Page, fetch_visible
from veil.domain.k8s import TRUNCATION_MARK, clip
from veil.domain.telemetry import (
    MAX_ATTRIBUTE_TEXT,
    MAX_ATTRIBUTES,
    MAX_SPAN_EVENTS,
    GetTraceInput,
    GetTraceResult,
    SearchTracesInput,
    SearchTracesResult,
    SpanEvent,
    SpanSummary,
    TraceSummary,
)
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.domain.visibility import mentions_hidden
from veil.ports.cluster_reader import JsonObject
from veil.ports.telemetry_reader import TracesReader

MAX_FETCH = 1000

_STATUS: dict[Any, Literal["ok", "error"]] = {
    "STATUS_CODE_OK": "ok",
    "STATUS_CODE_ERROR": "error",
    1: "ok",
    2: "error",
}


class SearchTracesTool:
    def __init__(self, traces: TracesReader, clock: Clock = utc_now) -> None:
        self._traces = traces
        self._clock = clock

    def call(self, arguments: dict[str, Any]) -> SearchTracesResult:
        try:
            request = SearchTracesInput.model_validate(arguments)
        except ValidationError as exc:
            return SearchTracesResult(error=invalid_input(exc))
        return self.run(request)

    def run(self, request: SearchTracesInput) -> SearchTracesResult:
        window = request.window(self._clock())

        def fetch(limit: int) -> Page[TraceSummary]:
            traces = self._traces.search_traces(request.query, window, limit)
            # Tempo adds the attributes used in the query to each match, so checking the whole
            # document also drops traces that matched on a hidden attribute.
            return Page(len(traces), [_summarize(t) for t in traces if not mentions_hidden(t)])

        try:
            found = fetch_visible(fetch, request.max_traces, MAX_FETCH)
        except ToolFailure as failure:
            return SearchTracesResult(error=safe_error(failure.error, request.query))
        return SearchTracesResult(traces=found.items, total=found.total, truncated=found.truncated)


def _summarize(trace: JsonObject) -> TraceSummary:
    root_service, root_name = trace.get("rootServiceName"), trace.get("rootTraceName")
    return TraceSummary(
        trace_id=str(trace["traceID"]).zfill(32),  # Tempo omits leading zeros
        root_service=root_service,
        root_name=clip(root_name, MAX_ATTRIBUTE_TEXT) if root_name else None,
        start=iso(int(trace.get("startTimeUnixNano", 0)) / 1e9),
        duration_ms=int(trace.get("durationMs", 0)),
    )


@dataclass(frozen=True)
class _Span:
    raw: JsonObject
    resource: dict[str, str]
    attributes: dict[str, str]
    start: int
    end: int

    @property
    def span_id(self) -> str:
        return _hex(self.raw.get("spanId"))

    @property
    def parent_id(self) -> str:
        return _hex(self.raw.get("parentSpanId"))

    @property
    def status(self) -> Literal["unset", "ok", "error"]:
        return _STATUS.get(self.raw.get("status", {}).get("code"), "unset")

    @property
    def hidden(self) -> bool:
        return mentions_hidden(
            [self.raw.get("name"), self.raw.get("status"), self.attributes, self.resource]
        )


def _hex(encoded: Any) -> str:
    """OTLP JSON from Tempo carries ids in base64."""
    return base64.b64decode(encoded).hex() if encoded else ""


def _value(value: JsonObject) -> str:
    """An OTLP AnyValue as text."""
    if "arrayValue" in value:
        return "[" + ", ".join(_value(v) for v in value["arrayValue"].get("values", [])) + "]"
    if "kvlistValue" in value:
        pairs = _attributes(value["kvlistValue"].get("values"))
        return "{" + ", ".join(f"{k}: {v}" for k, v in pairs.items()) + "}"
    if "boolValue" in value:
        return str(value["boolValue"]).lower()
    return str(next(iter(value.values()), ""))


def _attributes(raw: list[JsonObject] | None) -> dict[str, str]:
    return {a["key"]: _value(a.get("value", {})) for a in raw or []}


def _limited(attributes: dict[str, str], text_limit: int = MAX_ATTRIBUTE_TEXT) -> dict[str, str]:
    kept = {k: clip(v, text_limit) for k, v in list(attributes.items())[:MAX_ATTRIBUTES]}
    if len(attributes) > MAX_ATTRIBUTES:
        kept["..."] = f"{len(attributes) - MAX_ATTRIBUTES} more {TRUNCATION_MARK}"
    return kept


def _spans(trace: JsonObject) -> list[_Span]:
    spans = []
    for group in trace.get("resourceSpans", []):
        resource = _attributes(group.get("resource", {}).get("attributes"))
        for scope in group.get("scopeSpans", []):
            for raw in scope.get("spans", []):
                start = int(raw.get("startTimeUnixNano", 0))
                end = int(raw.get("endTimeUnixNano", start))
                spans.append(_Span(raw, resource, _attributes(raw.get("attributes")), start, end))
    return spans


def _visible_parent(span: _Span, by_id: dict[str, _Span]) -> str | None:
    """The nearest ancestor that is shown: a gap in the tree would point at a hidden span."""
    parent, seen = span.parent_id, {span.span_id}
    while parent in by_id and by_id[parent].hidden and parent not in seen:
        seen.add(parent)
        parent = by_id[parent].parent_id
    # Still hidden: a malformed trace where hidden spans are each other's parents.
    if parent in seen or (parent in by_id and by_id[parent].hidden):
        return None
    return parent or None


def _ms(nanoseconds: int) -> float:
    return round(nanoseconds / 1e6, 3)


def _events(span: _Span, origin: int) -> list[SpanEvent]:
    events = []
    for raw in span.raw.get("events", []):
        attributes = _attributes(raw.get("attributes"))
        if mentions_hidden([raw.get("name"), attributes]):
            continue
        offset = _ms(int(raw.get("timeUnixNano", origin)) - origin)
        events.append(
            SpanEvent(name=raw.get("name", ""), offset_ms=offset, attributes=_limited(attributes))
        )
    return events


class GetTraceTool:
    def __init__(self, traces: TracesReader) -> None:
        self._traces = traces

    def call(self, arguments: dict[str, Any]) -> GetTraceResult:
        try:
            request = GetTraceInput.model_validate(arguments)
        except ValidationError as exc:
            trace_id = str(arguments.get("trace_id", ""))[:32]
            return GetTraceResult(trace_id=trace_id, error=invalid_input(exc))
        return self.run(request)

    def run(self, request: GetTraceInput) -> GetTraceResult:
        trace_id = request.trace_id.lower().zfill(32)
        # One reply for a missing trace and for one whose spans are all hidden.
        not_found = GetTraceResult(
            trace_id=trace_id,
            error=ToolError.of(ToolErrorKind.NOT_FOUND, f'trace "{trace_id}" not found'),
        )
        try:
            spans = _spans(self._traces.trace(trace_id))
        except ToolFailure as failure:
            if failure.error.kind is ToolErrorKind.NOT_FOUND:
                return not_found
            return GetTraceResult(trace_id=trace_id, error=safe_error(failure.error, trace_id))
        by_id = {s.span_id: s for s in spans}
        visible = [s for s in spans if not s.hidden]
        if not visible:
            return not_found
        origin = min(s.start for s in visible)
        ranked = sorted(visible, key=lambda s: (s.status != "error", s.start - s.end))
        kept = sorted(ranked[: request.max_spans], key=lambda s: s.start)
        return GetTraceResult(
            trace_id=trace_id,
            start=iso(origin / 1e9),
            duration_ms=_ms(max(s.end for s in visible) - origin),
            spans=[self._summary(s, by_id, origin) for s in kept],
            total=len(visible),
            truncated=len(visible) > len(kept),
        )

    @staticmethod
    def _summary(span: _Span, by_id: dict[str, _Span], origin: int) -> SpanSummary:
        message = span.raw.get("status", {}).get("message")
        events = _events(span, origin)
        kind = span.raw.get("kind")
        return SpanSummary(
            span_id=span.span_id,
            parent_id=_visible_parent(span, by_id),
            service=span.resource.get("service.name"),
            pod=span.resource.get("k8s.pod.name"),
            name=clip(span.raw.get("name", ""), MAX_ATTRIBUTE_TEXT),
            kind=str(kind).removeprefix("SPAN_KIND_").lower() if kind else None,
            offset_ms=_ms(span.start - origin),
            duration_ms=_ms(span.end - span.start),
            status=span.status,
            status_message=clip(message) if message else None,
            attributes=_limited(span.attributes),
            events=events[:MAX_SPAN_EVENTS],
            events_dropped=max(0, len(events) - MAX_SPAN_EVENTS),
        )
