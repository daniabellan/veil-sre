"""Contracts of the k8s_get tool: compact summaries instead of raw Kubernetes objects.

Summaries keep what an SRE reads first (status, restarts, limits, events) and leave out
what wastes the agent's context or could leak data (env, args, annotations).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from veil.domain.tool_errors import ToolError

ResourceKind = Literal["pods", "deployments", "services", "events"]
DNS_NAME = r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$"
MAX_ITEMS = 200
MAX_TEXT = 500
TRUNCATION_MARK = "...[truncated]"


def clip(text: str, limit: int = MAX_TEXT) -> str:
    """Shorten long text, marking it so the agent knows something was cut."""
    return text if len(text) <= limit else text[: limit - len(TRUNCATION_MARK)] + TRUNCATION_MARK


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class K8sGetInput(_Frozen):
    kind: ResourceKind
    namespace: str = Field(default="shop", pattern=DNS_NAME, max_length=63)
    name: str | None = Field(
        default=None,
        pattern=DNS_NAME,
        max_length=253,
        description="One object by name; for events, the object the events are about.",
    )
    max_items: int = Field(default=50, ge=1, le=MAX_ITEMS)


class ContainerResources(_Frozen):
    name: str
    image: str
    requests: dict[str, str] = {}
    limits: dict[str, str] = {}


class PodSummary(_Frozen):
    name: str
    phase: str
    ready: bool
    restarts: int = Field(description="Restarts of all containers, init containers included.")
    last_termination_reason: str | None = Field(
        default=None,
        description="Why a container last died, e.g. OOMKilled or Error; init containers count.",
    )
    waiting_reason: str | None = Field(
        default=None, description="Why a container is not running, e.g. CrashLoopBackOff."
    )
    started_at: str | None = None


class DeploymentSummary(_Frozen):
    name: str
    desired: int
    ready: int
    available: int
    updated: int
    containers: list[ContainerResources]


class ServiceSummary(_Frozen):
    name: str
    type: str
    cluster_ip: str | None = None
    ports: list[str]
    selector: dict[str, str] = {}


class EventSummary(_Frozen):
    type: str
    reason: str
    object: str
    message: str
    count: int
    last_seen: str | None = None


class K8sGetResult(_Frozen):
    kind: ResourceKind
    namespace: str
    pods: list[PodSummary] = []
    deployments: list[DeploymentSummary] = []
    services: list[ServiceSummary] = []
    events: list[EventSummary] = []
    total: int = Field(default=0, description="Matching objects before max_items was applied.")
    truncated: bool = Field(default=False, description="True if total > returned items.")
    error: ToolError | None = None
