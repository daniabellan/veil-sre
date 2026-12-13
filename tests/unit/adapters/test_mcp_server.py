"""The MCP server, called in-process through the official MCP client."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp import Client

from veil.adapters.mcp_server import build_server
from veil.domain.k8s import ResourceKind
from veil.ports.cluster_reader import JsonObject


class FakeCluster:
    def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
        return [{"metadata": {"name": "cart-1"}, "status": {"phase": "Running"}}]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_tools_are_listed_as_read_only() -> None:
    async def list_tools() -> Any:
        async with Client(build_server(FakeCluster())) as client:
            return (await client.list_tools()).tools

    (tool,) = run(list_tools())
    assert tool.name == "k8s_get"
    assert tool.annotations.read_only_hint is True
    assert tool.annotations.destructive_hint is False
    assert tool.output_schema is not None


def test_k8s_get_returns_structured_content() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster())) as client:
            return await client.call_tool("k8s_get", {"kind": "pods"})

    result = run(call())
    assert result.is_error is False
    assert result.structured_content["pods"][0]["name"] == "cart-1"
    assert result.structured_content["error"] is None


def test_unknown_kind_is_rejected_by_the_schema() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster())) as client:
            return await client.call_tool("k8s_get", {"kind": "secrets"})

    assert run(call()).is_error is True
