"""MCP server exposing Veil's read-only investigation tools (F1-05).

Run it with ``uv run veil-mcp``: it speaks MCP over stdio, so the agent loop (F1-06) or any
MCP client starts it as a subprocess. Every tool is read-only and returns a Pydantic model
with an ``error`` field instead of raising, so the agent can recover from failures.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, Field

from veil.adapters.kubectl_cluster_reader import (
    AGENT_USER,
    DEFAULT_KUBECONFIG,
    KubectlClusterReader,
)
from veil.adapters.service_proxy import ServiceProxyTelemetry
from veil.agent.tools.k8s import K8sGetTool
from veil.agent.tools.logs import QueryLogsTool
from veil.agent.tools.metrics import QueryMetricsTool
from veil.agent.tools.traces import GetTraceTool, SearchTracesTool
from veil.domain.k8s import DNS_NAME, MAX_ITEMS, K8sGetResult, ResourceKind
from veil.domain.telemetry import (
    DEFAULT_LINES,
    DEFAULT_LOOKBACK_MIN,
    DEFAULT_SERIES,
    DEFAULT_SPANS,
    DEFAULT_TRACES,
    MAX_LINES,
    MAX_LOOKBACK_MIN,
    MAX_METRICS_LOOKBACK_MIN,
    MAX_QUERY,
    MAX_SERIES,
    MAX_SPANS,
    MAX_TRACES,
    TRACE_ID,
    GetTraceResult,
    MetricsMode,
    QueryLogsResult,
    QueryMetricsResult,
    SearchTracesResult,
)
from veil.domain.tool_errors import ToolFailure
from veil.ports.cluster_reader import ClusterReader
from veil.ports.telemetry_reader import TelemetryReader

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

INSTRUCTIONS = (
    "Read-only tools to investigate incidents in the shop running on Kubernetes. "
    "Tools never change anything. Each result has an `error` field: when it is set, read "
    "`kind` and `retryable` to decide whether to fix the arguments, narrow the query or stop."
)


End = Annotated[
    AwareDatetime | None,
    Field(description="End of the time range, ISO 8601 with time zone. Default: now."),
]
Lookback = Annotated[
    int, Field(ge=1, le=MAX_LOOKBACK_MIN, description="Minutes before `end` to search.")
]
MaxSeries = Annotated[int, Field(ge=1, le=MAX_SERIES, description="Maximum series to return.")]


def build_server(cluster: ClusterReader, telemetry: TelemetryReader) -> MCPServer:
    server = MCPServer("veil", instructions=INSTRUCTIONS)
    k8s = K8sGetTool(cluster)

    @server.tool(annotations=READ_ONLY)
    def k8s_get(
        kind: Annotated[ResourceKind, Field(description="What to list.")],
        namespace: Annotated[
            str, Field(pattern=DNS_NAME, max_length=63, description="Kubernetes namespace.")
        ] = "shop",
        name: Annotated[
            str | None,
            Field(
                pattern=DNS_NAME,
                max_length=253,
                description="One object by name; for events, the object they are about.",
            ),
        ] = None,
        max_items: Annotated[
            int, Field(ge=1, le=MAX_ITEMS, description="Maximum objects to return.")
        ] = 50,
    ) -> K8sGetResult:
        """Summaries of Kubernetes pods, deployments, services or events in a namespace.

        Pods show phase, readiness, restarts and the last termination reason (e.g. OOMKilled).
        Deployments show replica counts and each container's image, requests and limits.
        Events are newest first; with `name`, only events about that object. `total` counts
        all matches and `truncated` is true when more than `max_items` (max 200) exist.
        """
        return k8s.call(
            {"kind": kind, "namespace": namespace, "name": name, "max_items": max_items}
        )

    _add_telemetry_tools(server, telemetry)
    return server


def _add_telemetry_tools(server: MCPServer, telemetry: TelemetryReader) -> None:
    metrics, logs = QueryMetricsTool(telemetry), QueryLogsTool(telemetry)
    search, trace = SearchTracesTool(telemetry), GetTraceTool(telemetry)

    @server.tool(annotations=READ_ONLY)
    def query_metrics(
        query: Annotated[str, Field(min_length=1, max_length=MAX_QUERY, description="PromQL.")],
        mode: Annotated[
            MetricsMode, Field(description="A time range, or one instant at `end`.")
        ] = "range",
        end: End = None,
        lookback_minutes: Annotated[
            int,
            Field(
                ge=1,
                le=MAX_METRICS_LOOKBACK_MIN,
                description="Minutes before `end` to cover; ignored in instant mode.",
            ),
        ] = DEFAULT_LOOKBACK_MIN,
        max_series: MaxSeries = DEFAULT_SERIES,
    ) -> QueryMetricsResult:
        """Run a PromQL query against Prometheus.

        Each series lists its values from `first_time`, one every `step_seconds` (at most 60
        points; the step grows with the range). Aggregate with sum/topk to stay under
        `max_series`: `total` counts all matching series and `truncated` says if some are missing.
        Metrics from Kubernetes use the label `namespace`; metrics the services send themselves
        use `k8s_namespace_name` and `job` ("opentelemetry-demo/<service>").
        """
        return metrics.call(
            {
                "query": query,
                "mode": mode,
                "end": end,
                "lookback_minutes": lookback_minutes,
                "max_series": max_series,
            }
        )

    @server.tool(annotations=READ_ONLY)
    def query_logs(
        query: Annotated[
            str,
            Field(
                min_length=1,
                max_length=MAX_QUERY,
                description='LogQL, e.g. {service_name="cart"} |= "error".',
            ),
        ],
        end: End = None,
        lookback_minutes: Lookback = DEFAULT_LOOKBACK_MIN,
        max_lines: Annotated[
            int, Field(ge=1, le=MAX_LINES, description="Maximum log lines to return.")
        ] = DEFAULT_LINES,
        max_series: MaxSeries = DEFAULT_SERIES,
    ) -> QueryLogsResult:
        """Run a LogQL query against Loki, limited to the shop's namespace.

        Log queries fill `lines`, newest first. Metric queries, e.g.
        sum by (service_name) (count_over_time({service_name=~".+"} |= "error" [5m])),
        fill `series`, one value every `step_seconds` from `first_time`. Useful labels:
        service_name, k8s_pod_name, detected_level, trace_id. Comments are not supported.
        """
        return logs.call(
            {
                "query": query,
                "end": end,
                "lookback_minutes": lookback_minutes,
                "max_lines": max_lines,
                "max_series": max_series,
            }
        )

    @server.tool(annotations=READ_ONLY)
    def search_traces(
        query: Annotated[
            str,
            Field(
                min_length=1,
                max_length=MAX_QUERY,
                description='TraceQL, e.g. {resource.service.name="cart" && status=error}.',
            ),
        ],
        end: End = None,
        lookback_minutes: Lookback = DEFAULT_LOOKBACK_MIN,
        max_traces: Annotated[
            int, Field(ge=1, le=MAX_TRACES, description="Maximum traces to return.")
        ] = DEFAULT_TRACES,
    ) -> SearchTracesResult:
        """Find traces with a TraceQL query against Tempo.

        Returns each trace's id, root span, start and duration; read one with `get_trace`.
        The traces are a sample of the matches, not the newest or the slowest: add conditions
        such as `duration > 1s` to find those.
        """
        return search.call(
            {
                "query": query,
                "end": end,
                "lookback_minutes": lookback_minutes,
                "max_traces": max_traces,
            }
        )

    @server.tool(annotations=READ_ONLY)
    def get_trace(
        trace_id: Annotated[str, Field(pattern=TRACE_ID, description="Hexadecimal trace id.")],
        max_spans: Annotated[
            int, Field(ge=1, le=MAX_SPANS, description="Maximum spans to return.")
        ] = DEFAULT_SPANS,
    ) -> GetTraceResult:
        """The spans of one trace: service, parent, timing, status, attributes and events.

        Spans are ordered by start. If there are more than `max_spans`, the ones with errors
        and then the slowest are kept, so a `parent_id` may refer to a span that is not shown.
        """
        return trace.call({"trace_id": trace_id, "max_spans": max_spans})


def main() -> None:
    kubeconfig = Path(os.environ.get("VEIL_AGENT_KUBECONFIG", str(DEFAULT_KUBECONFIG)))
    if not kubeconfig.is_file():
        raise SystemExit(
            f"{kubeconfig} not found: run `make agent-access` to create the agent's "
            "read-only credentials. The tools never use your own kubeconfig."
        )
    cluster = KubectlClusterReader(kubeconfig)
    try:
        user = cluster.whoami()
    except ToolFailure as failure:
        message = f"cannot check the identity of {kubeconfig}: {failure.error.message}"
        raise SystemExit(message) from failure
    if user != AGENT_USER:
        raise SystemExit(
            f"{kubeconfig} authenticates as {user!r}, not {AGENT_USER!r}: the tools only run "
            "with the agent's own read-only credentials (`make agent-access`)."
        )
    build_server(cluster, ServiceProxyTelemetry(kubeconfig)).run()
