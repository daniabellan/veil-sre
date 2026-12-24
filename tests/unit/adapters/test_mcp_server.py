"""The MCP server, called in-process through the official MCP client."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from veil.adapters import mcp_server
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


def test_input_schema_publishes_the_limits() -> None:
    async def list_tools() -> Any:
        async with Client(build_server(FakeCluster())) as client:
            return (await client.list_tools()).tools

    (tool,) = run(list_tools())
    properties = tool.input_schema["properties"]
    assert properties["max_items"]["maximum"] == 200
    assert properties["max_items"]["minimum"] == 1
    assert "pattern" in properties["namespace"]
    assert all("description" in p for p in properties.values())


def test_out_of_range_max_items_is_rejected_before_the_tool_runs() -> None:
    async def call() -> Any:
        async with Client(build_server(FakeCluster())) as client:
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
