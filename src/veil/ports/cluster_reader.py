"""Read-only access to Kubernetes objects, as raw JSON documents."""

from __future__ import annotations

from typing import Any, Protocol

from veil.domain.k8s import ResourceKind

JsonObject = dict[str, Any]


class ClusterReader(Protocol):
    def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
        """Objects of a kind; with ``name``, only that object (for events, the involved object).

        Raises ToolFailure with a structured error.
        """
        ...
