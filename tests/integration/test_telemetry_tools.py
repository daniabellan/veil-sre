"""The telemetry tools against kind-veil, with the agent's own credentials.

Needs `make cluster-up demo agent-access` (`make test-integration` runs agent-access first)
and the shop's load generator running. The default 30 min range is well after the stores
stopped accepting flagd data, so nothing here depends on old blocks.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters

from veil.adapters.kubectl_cluster_reader import DEFAULT_KUBECONFIG
from veil.adapters.service_proxy import ServiceProxyTelemetry
from veil.agent.tools.logs import QueryLogsTool
from veil.agent.tools.metrics import QueryMetricsTool
from veil.agent.tools.traces import GetTraceTool, SearchTracesTool
from veil.domain.tool_errors import ToolErrorKind
from veil.domain.visibility import is_hidden_log

pytestmark = pytest.mark.integration

KUBECONFIG = Path(os.environ.get("VEIL_AGENT_KUBECONFIG", str(DEFAULT_KUBECONFIG)))


@pytest.fixture(scope="module")
def telemetry() -> ServiceProxyTelemetry:
    if not KUBECONFIG.is_file():
        pytest.fail(f"{KUBECONFIG} missing: run `make agent-access`")
    return ServiceProxyTelemetry(KUBECONFIG)


def test_query_metrics_range_and_instant(telemetry: ServiceProxyTelemetry) -> None:
    tool = QueryMetricsTool(telemetry)
    query = 'sum by (pod) (kube_pod_status_ready{namespace="shop", condition="true"})'
    ranged = tool.call({"query": query, "lookback_minutes": 10})
    assert ranged.error is None, ranged.error
    assert ranged.total > 10
    assert 1 < len(ranged.series[0].values) <= 60
    instant = tool.call({"query": query, "mode": "instant", "max_series": 2})
    assert (len(instant.series), instant.truncated) == (2, True)


def test_query_logs_lines_and_series(telemetry: ServiceProxyTelemetry) -> None:
    tool = QueryLogsTool(telemetry)
    lines = tool.call({"query": '{service_name=~".+"}', "max_lines": 20})
    assert lines.error is None, lines.error
    assert (len(lines.lines), lines.truncated) == (20, True)
    assert all(line.service and line.pod for line in lines.lines)
    times = [line.time for line in lines.lines]
    assert times == sorted(times, reverse=True)
    series = tool.call({"query": 'sum by (service_name) (rate({service_name=~".+"}[5m]))'})
    assert series.error is None, series.error
    assert "cart" in {s.labels["service_name"] for s in series.series}


@pytest.mark.parametrize(
    "query",
    [
        'sum by (k8s_namespace_name) (count_over_time({service_name=~".+"}[5m]))',
        'sum by (k8s_namespace_name) (count_over_time({k8s_namespace_name=~".+"}[5m]))',
    ],
)
def test_logs_of_other_namespaces_are_never_counted(
    telemetry: ServiceProxyTelemetry, query: str
) -> None:
    result = QueryLogsTool(telemetry).call({"query": query})
    assert [s.labels for s in result.series] == [{"k8s_namespace_name": "shop"}]
    other = '{k8s_namespace_name="observability"}'
    assert QueryLogsTool(telemetry).call({"query": other}).total == 0


@pytest.mark.parametrize(
    "query",
    [
        '/* " */ {service_name="loki"} /* " */',
        '{service_name="cart"} |= `"` or `{` // "\n',
        '{service_name=~"loki|tempo"}',
    ],
)
def test_crafted_queries_cannot_leave_the_shop(
    telemetry: ServiceProxyTelemetry, query: str
) -> None:
    assert QueryLogsTool(telemetry).call({"query": query}).lines == []


def test_search_traces_then_get_trace(telemetry: ServiceProxyTelemetry) -> None:
    found = SearchTracesTool(telemetry).call(
        {"query": '{resource.service.name="checkout"}', "max_traces": 3}
    )
    assert found.error is None, found.error
    assert found.traces
    trace = GetTraceTool(telemetry).call({"trace_id": found.traces[0].trace_id})
    assert trace.error is None, trace.error
    assert "checkout" in {s.service for s in trace.spans}
    ids = {s.span_id for s in trace.spans}
    assert any(s.parent_id in ids for s in trace.spans)  # ids are decoded consistently


def test_a_missing_trace_is_not_found(telemetry: ServiceProxyTelemetry) -> None:
    result = GetTraceTool(telemetry).call({"trace_id": "1"})
    assert result.error is not None
    assert result.error.kind is ToolErrorKind.NOT_FOUND


def test_syntax_errors_carry_the_backends_message(telemetry: ServiceProxyTelemetry) -> None:
    errors = [
        QueryMetricsTool(telemetry).call({"query": "sum("}).error,
        QueryLogsTool(telemetry).call({"query": "{a="}).error,
        SearchTracesTool(telemetry).call({"query": "{foo"}).error,
    ]
    for error in errors:
        assert error is not None
        assert error.kind is ToolErrorKind.INVALID_INPUT
        assert "parse error" in error.message


@pytest.mark.parametrize("name", ["flagd", "fl.gd", "flagservice"])
def test_flagd_reads_like_a_missing_component(telemetry: ServiceProxyTelemetry, name: str) -> None:
    """Aggregates carry no labels to filter on, so this also checks the stores themselves."""

    def replies(word: str) -> list[str]:
        metrics, logs = QueryMetricsTool(telemetry), QueryLogsTool(telemetry)
        search = SearchTracesTool(telemetry)
        instant = {"mode": "instant"}
        results = [
            metrics.call({"query": f'count({{pod=~".*{word}.*"}})', **instant}),
            metrics.call({"query": f'count({{container=~".*{word}.*"}})', **instant}),
            metrics.call({"query": f'count({{server_address=~".*{word}.*"}})', **instant}),
            logs.call({"query": f'{{k8s_pod_name=~".*{word}.*"}}'}),
            logs.call({"query": f'sum(count_over_time({{app=~".*"}} |~ "{word}" [5m]))'}),
            search.call({"query": f'{{span.server.address=~".*{word}.*"}}'}),
            search.call({"query": f'{{span.http.url=~".*{word}.*"}}'}),
            search.call({"query": f'{{name=~".*{word}.*"}}'}),
        ]
        return [r.model_dump_json() for r in results]

    assert replies(name) == replies("veil-no-such-thing")


def test_broad_queries_show_no_flagd(telemetry: ServiceProxyTelemetry) -> None:
    metrics = QueryMetricsTool(telemetry).call(
        {"query": 'count by (pod, container) ({namespace="shop"})', "mode": "instant"}
        | {"max_series": 50}
    )
    logs = QueryLogsTool(telemetry).call({"query": "{service_name=~`.+`}", "max_lines": 200})
    found = SearchTracesTool(telemetry).call({"query": "{}", "max_traces": 10})
    traces = [GetTraceTool(telemetry).call({"trace_id": t.trace_id}) for t in found.traces]
    assert metrics.series
    assert logs.lines
    assert traces
    results: list[Any] = [metrics, logs, found, *traces]
    for result in results:
        assert result.error is None, result.error
        assert not is_hidden_log(result.model_dump_json())


def test_veil_mcp_serves_the_telemetry_tools_over_stdio(telemetry: ServiceProxyTelemetry) -> None:
    server = StdioServerParameters(
        command="uv",
        args=["run", "--quiet", "veil-mcp"],
        env={**os.environ, "VEIL_AGENT_KUBECONFIG": str(KUBECONFIG.resolve())},
    )

    async def call() -> list[Any]:
        async with Client(server) as client:
            found = await client.call_tool("search_traces", {"query": "{}", "max_traces": 1})
            trace_id = found.structured_content["traces"][0]["trace_id"]
            return [
                found,
                await client.call_tool("get_trace", {"trace_id": trace_id}),
                await client.call_tool("query_metrics", {"query": "up", "mode": "instant"}),
                await client.call_tool("query_logs", {"query": '{service_name="cart"}'}),
            ]

    for result in asyncio.run(call()):
        assert result.is_error is False
        assert result.structured_content["error"] is None
