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
from pydantic import Field

from veil.adapters.kubectl_cluster_reader import (
    AGENT_USER,
    DEFAULT_KUBECONFIG,
    KubectlClusterReader,
)
from veil.agent.tools.k8s import K8sGetTool
from veil.domain.k8s import DNS_NAME, MAX_ITEMS, K8sGetResult, ResourceKind
from veil.domain.tool_errors import ToolFailure
from veil.ports.cluster_reader import ClusterReader

READ_ONLY = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)

INSTRUCTIONS = (
    "Read-only tools to investigate incidents in the shop running on Kubernetes. "
    "Tools never change anything. Each result has an `error` field: when it is set, read "
    "`kind` and `retryable` to decide whether to fix the arguments, narrow the query or stop."
)


def build_server(cluster: ClusterReader) -> MCPServer:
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

    return server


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
    build_server(cluster).run()
