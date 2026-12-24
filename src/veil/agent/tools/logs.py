"""The query_logs tool: LogQL, always limited to the shop's namespace."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from veil.agent.tools.errors import invalid_input, safe_error
from veil.agent.tools.metrics import Clock, utc_now
from veil.agent.tools.series import iso, parse_series
from veil.agent.tools.visible import Page, fetch_visible
from veil.domain.k8s import clip
from veil.domain.telemetry import LogLine, QueryLogsInput, QueryLogsResult
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.domain.visibility import is_hidden_log, mentions_hidden
from veil.ports.cluster_reader import JsonObject
from veil.ports.telemetry_reader import LogsReader

NAMESPACE_MATCHER = 'k8s_namespace_name="shop"'
_POSITIONS = f"(positions count the matcher {NAMESPACE_MATCHER} added to every selector)"


MAX_FETCH = 5000  # Loki's default max_entries_limit_per_query


class _MetricReply(Exception):
    """The query was a metric query: its reply holds series, not lines."""

    def __init__(self, data: JsonObject) -> None:
        super().__init__()
        self.data = data


def _unsupported(what: str) -> ToolFailure:
    return ToolFailure(ToolError.of(ToolErrorKind.INVALID_INPUT, f"{what} are not supported"))


def scope_to_shop(logql: str) -> str:
    """Add the namespace matcher to every stream selector.

    In LogQL an unquoted ``{`` only ever opens a stream selector, so it is enough to skip
    strings. Syntax this scanner could read differently from Loki is refused, so a selector
    cannot be smuggled past it: single quotes, line breaks inside double quotes and comments
    (# and, because Loki's lexer is built on Go's, // and /* */ too).
    """
    out: list[str] = []
    i = 0
    while i < len(logql):
        char = logql[i]
        if char in '"`':
            end = i + 1
            while end < len(logql) and logql[end] != char:
                end += 2 if char == '"' and logql[end] == "\\" else 1
            if end >= len(logql):
                raise ToolFailure(
                    ToolError.of(ToolErrorKind.INVALID_INPUT, "the query has an unclosed string")
                )
            text = logql[i : end + 1]
            if char == '"' and ("\n" in text or "\r" in text):
                raise _unsupported("line breaks inside double quotes")
            out.append(text)
            i = end + 1
            continue
        if char in "#'" or logql.startswith(("//", "/*"), i):
            raise _unsupported("comments and single quotes")
        out.append(char)
        if char == "{":
            empty = logql[i + 1 :].lstrip().startswith("}")
            out.append(NAMESPACE_MATCHER if empty else f"{NAMESPACE_MATCHER}, ")
        i += 1
    return "".join(out)


def _lines(streams: list[JsonObject]) -> list[LogLine]:
    entries = [
        (int(time), str(text), stream.get("stream", {}))
        for stream in streams
        if not mentions_hidden(stream.get("stream", {}))
        # Second barrier behind scope_to_shop.
        and stream.get("stream", {}).get("k8s_namespace_name", "shop") == "shop"
        for time, text, *_ in stream.get("values", [])
        if not is_hidden_log(str(text))
    ]
    entries.sort(key=lambda entry: entry[0], reverse=True)
    return [
        LogLine(
            time=iso(time / 1e9),
            service=labels.get("service_name"),
            pod=labels.get("k8s_pod_name"),
            level=labels.get("detected_level") or labels.get("severity_text"),
            trace_id=labels.get("trace_id"),
            text=clip(text),
        )
        for time, text, labels in entries
    ]


class QueryLogsTool:
    def __init__(self, logs: LogsReader, clock: Clock = utc_now) -> None:
        self._logs = logs
        self._clock = clock

    def call(self, arguments: dict[str, Any]) -> QueryLogsResult:
        try:
            request = QueryLogsInput.model_validate(arguments)
        except ValidationError as exc:
            return QueryLogsResult(error=invalid_input(exc))
        return self.run(request)

    def run(self, request: QueryLogsInput) -> QueryLogsResult:
        window = request.window(self._clock())
        try:
            query = scope_to_shop(request.query)
        except ToolFailure as failure:
            return QueryLogsResult(error=failure.error)

        def fetch(limit: int) -> Page[LogLine]:
            data = self._logs.logs_range(query, window, limit)
            if data.get("resultType") != "streams":
                raise _MetricReply(data)
            streams = data.get("result") or []
            return Page(sum(len(s.get("values", [])) for s in streams), _lines(streams))

        try:
            try:
                found = fetch_visible(fetch, request.max_lines, MAX_FETCH)
            except _MetricReply as reply:
                parsed = parse_series(reply.data, request.max_series, window.step)
                return QueryLogsResult(
                    **dict(parsed.table),
                    total=parsed.total,
                    truncated=parsed.total > len(parsed.table.series),
                )
        except ToolFailure as failure:
            return QueryLogsResult(error=safe_error(failure.error, request.query, _POSITIONS))
        return QueryLogsResult(lines=found.items, total=found.total, truncated=found.truncated)
