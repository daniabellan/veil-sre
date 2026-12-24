"""The MCP server, called in-process through the official MCP client."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from veil.adapters import mcp_server
from veil.adapters.mcp_server import build_server
from veil.domain.k8s import ResourceKind
from veil.domain.telemetry import Window
from veil.ports.cluster_reader import JsonObject


class FakeCluster:
    def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
        return [{"metadata": {"name": "cart-1"}, "status": {"phase": "Running"}}]


class FakeTelemetry:
    def metrics_range(self, promql: str, window: Window) -> JsonObject:
        return {"resultType": "matrix", "result": [{"metric": {}, "values": [[0, "1"]]}]}

    def metrics_instant(self, promql: str, at: datetime) -> JsonObject:
        return {"resultType": "vector", "result": []}

    def logs_range(self, logql: str, window: Window, limit: int) -> JsonObject:
        return {"resultType": "streams", "result": []}

    def search_traces(self, traceql: str, window: Window, limit: int) -> list[JsonObject]:
        return []

    def trace(self, trace_id: str) -> JsonObject:
        return {}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_tools_are_listed_as_read_only() -> None:
    async def list_tools() -> Any:
        async with Client(build_server(FakeCluster(), FakeTelemetry())) as client:
            return (await client.list_tools()).tools

    tools = run(list_tools())
    assert {t.name for t in tools} == {
        "k8s_get",
        "query_metrics",
        "query_logs",
        "search_traces",
        "get_trace",
    }
    for tool in tools:
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.output_schema is not None


def test_k8s_get_returns_structured_content() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster(), FakeTelemetry())) as client:
            return await client.call_tool("k8s_get", {"kind": "pods"})

    result = run(call())
    assert result.is_error is False
    assert result.structured_content["pods"][0]["name"] == "cart-1"
    assert result.structured_content["error"] is None


def test_unknown_kind_is_rejected_by_the_schema() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster(), FakeTelemetry())) as client:
            return await client.call_tool("k8s_get", {"kind": "secrets"})

    assert run(call()).is_error is True


def test_input_schema_publishes_the_limits() -> None:
    async def list_tools() -> Any:
        async with Client(build_server(FakeCluster(), FakeTelemetry())) as client:
            return (await client.list_tools()).tools

    properties = {t.name: t.input_schema["properties"] for t in run(list_tools())}
    assert properties["k8s_get"]["max_items"]["maximum"] == 200
    assert properties["k8s_get"]["max_items"]["minimum"] == 1
    assert "pattern" in properties["k8s_get"]["namespace"]
    assert properties["query_metrics"]["lookback_minutes"]["maximum"] == 1440
    assert properties["query_logs"]["lookback_minutes"]["maximum"] == 360
    assert "pattern" in properties["get_trace"]["trace_id"]
    assert all("description" in p for tool in properties.values() for p in tool.values())


def test_telemetry_tools_return_structured_content() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster(), FakeTelemetry())) as client:
            arguments = {"query": "up", "end": "2026-01-01T12:00:00Z"}
            return [
                await client.call_tool("query_metrics", arguments),
                await client.call_tool("query_logs", {**arguments, "query": "{}"}),
                await client.call_tool("search_traces", {**arguments, "query": "{}"}),
                await client.call_tool("get_trace", {"trace_id": "ab"}),
            ]

    metrics, logs, search, trace = run(call())
    assert metrics.structured_content["series"][0]["values"] == ["1"]
    assert logs.structured_content["error"] is None
    assert search.structured_content["total"] == 0
    assert trace.structured_content["error"]["kind"] == "not_found"


def test_out_of_range_max_items_is_rejected_before_the_tool_runs() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster(), FakeTelemetry())) as client:
            return await client.call_tool("k8s_get", {"kind": "pods", "max_items": 10_000})

    assert run(call()).is_error is True


class WrongIdentity:
    def __init__(self, user: str) -> None:
        self.user = user

    def whoami(self) -> str:
        return self.user


def test_veil_mcp_refuses_to_start_with_any_identity_but_the_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kubeconfig = tmp_path / "admin.kubeconfig"
    kubeconfig.write_text("not used: whoami is faked\n")
    monkeypatch.setenv("VEIL_AGENT_KUBECONFIG", str(kubeconfig))
    monkeypatch.setattr(
        mcp_server, "KubectlClusterReader", lambda _path: WrongIdentity("kubernetes-admin")
    )
    with pytest.raises(SystemExit, match="kubernetes-admin"):
        mcp_server.main()
