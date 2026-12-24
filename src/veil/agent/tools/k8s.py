"""The k8s_get tool: summaries of pods, deployments, services and events."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from veil.domain.k8s import (
    ContainerResources,
    DeploymentSummary,
    EventSummary,
    K8sGetInput,
    K8sGetResult,
    PodSummary,
    ResourceKind,
    ServiceSummary,
    clip,
)
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.domain.visibility import is_hidden, mentions_hidden
from veil.ports.cluster_reader import ClusterReader, JsonObject


def _str_map(value: Any) -> dict[str, str]:
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def _termination_reason(container: JsonObject, *, init: bool) -> str | None:
    """Why a container last died: its current state first (a first OOM kill is only there
    until the restart), then its previous one. An init container that exited normally
    (Completed) did its job, so that is not a failure."""
    for state in (container.get("state", {}), container.get("lastState", {})):
        reason = (state.get("terminated") or {}).get("reason")
        if reason and not (init and reason == "Completed"):
            return str(reason)
    return None


def summarize_pod(obj: JsonObject) -> PodSummary:
    status = obj.get("status", {})
    containers = status.get("containerStatuses") or []
    init_containers = status.get("initContainerStatuses") or []
    # Init containers go first: while one fails, the main containers only wait for it.
    tagged = [(c, True) for c in init_containers] + [(c, False) for c in containers]
    terminated = next((r for c, init in tagged if (r := _termination_reason(c, init=init))), None)
    waiting = next(
        (
            str(c["state"]["waiting"].get("reason"))
            for c, _ in tagged
            if c.get("state", {}).get("waiting", {}).get("reason")
            and c["state"]["waiting"]["reason"] != "PodInitializing"
        ),
        None,
    )
    return PodSummary(
        name=obj["metadata"]["name"],
        phase=status.get("phase", "Unknown"),
        ready=bool(containers) and all(c.get("ready", False) for c in containers),
        restarts=sum(int(c.get("restartCount", 0)) for c, _ in tagged),
        last_termination_reason=terminated,
        waiting_reason=waiting,
        started_at=status.get("startTime"),
    )


def summarize_deployment(obj: JsonObject) -> DeploymentSummary:
    spec, status = obj.get("spec", {}), obj.get("status", {})
    containers = spec.get("template", {}).get("spec", {}).get("containers", [])
    return DeploymentSummary(
        name=obj["metadata"]["name"],
        desired=int(spec.get("replicas", 1)),
        ready=int(status.get("readyReplicas", 0)),
        available=int(status.get("availableReplicas", 0)),
        updated=int(status.get("updatedReplicas", 0)),
        containers=[
            ContainerResources(
                name=c["name"],
                image=c.get("image", ""),
                requests=_str_map(c.get("resources", {}).get("requests")),
                limits=_str_map(c.get("resources", {}).get("limits")),
            )
            for c in containers
        ],
    )


def summarize_service(obj: JsonObject) -> ServiceSummary:
    spec = obj.get("spec", {})
    return ServiceSummary(
        name=obj["metadata"]["name"],
        type=spec.get("type", "ClusterIP"),
        cluster_ip=spec.get("clusterIP"),
        ports=[f"{p.get('port')}/{p.get('protocol', 'TCP')}" for p in spec.get("ports", [])],
        selector=_str_map(spec.get("selector")),
    )


def _event_last_seen(obj: JsonObject) -> str | None:
    # Repeated events are deduplicated into a series; then the latest time is only there.
    series = obj.get("series") or {}
    seen = series.get("lastObservedTime") or obj.get("lastTimestamp") or obj.get("eventTime")
    return str(seen) if seen else None


def _event_count(obj: JsonObject) -> int:
    series = obj.get("series") or {}
    return int(series.get("count") or obj.get("count") or 1)


def summarize_event(obj: JsonObject) -> EventSummary:
    involved = obj.get("involvedObject", {})
    return EventSummary(
        type=obj.get("type", ""),
        reason=obj.get("reason", ""),
        object=f"{involved.get('kind', '')}/{involved.get('name', '')}",
        message=clip(obj.get("message", "")),
        count=_event_count(obj),
        last_seen=_event_last_seen(obj),
    )


_SUMMARIZERS: dict[ResourceKind, Callable[[JsonObject], BaseModel]] = {
    "pods": summarize_pod,
    "deployments": summarize_deployment,
    "services": summarize_service,
    "events": summarize_event,
}


def _visible(kind: ResourceKind, obj: JsonObject) -> bool:
    texts = [obj.get("metadata", {}).get("name", "")]
    texts += _str_map(obj.get("metadata", {}).get("labels")).values()
    if kind == "events":
        texts += [obj.get("involvedObject", {}).get("name", ""), obj.get("message", "")]
    # The summary is checked too: it is what the agent sees (e.g. container names, images).
    return not any(is_hidden(t) for t in texts) and not mentions_hidden(
        _SUMMARIZERS[kind](obj).model_dump()
    )


def _newest_first(kind: ResourceKind, objects: list[JsonObject]) -> list[JsonObject]:
    if kind != "events":
        return sorted(objects, key=lambda o: o.get("metadata", {}).get("name", ""))
    return sorted(
        objects,
        key=lambda o: _event_last_seen(o) or "",
        reverse=True,
    )


class K8sGetTool:
    def __init__(self, cluster: ClusterReader) -> None:
        self._cluster = cluster

    def call(self, arguments: dict[str, Any]) -> K8sGetResult:
        """Validate raw arguments; invalid ones become an INVALID_INPUT error, not an exception."""
        try:
            request = K8sGetInput.model_validate(arguments)
        except ValidationError as exc:
            fallback: ResourceKind = "pods"
            kind = next((k for k in _SUMMARIZERS if k == arguments.get("kind")), fallback)
            return K8sGetResult(
                kind=kind,
                namespace=str(arguments.get("namespace", "shop")),
                error=ToolError.of(ToolErrorKind.INVALID_INPUT, str(exc)),
            )
        return self.run(request)

    def run(self, request: K8sGetInput) -> K8sGetResult:
        # A hidden object must get exactly the reply a missing one gets. So the cluster is asked
        # as usual (a forbidden namespace stays forbidden), hidden objects are dropped from the
        # answer, and a named lookup that ends up empty gets one normalised not_found message.
        empty = K8sGetResult(kind=request.kind, namespace=request.namespace)
        named = request.name is not None and request.kind != "events"
        not_found = ToolError.of(
            ToolErrorKind.NOT_FOUND, f'{request.kind} "{request.name}" not found'
        )
        try:
            objects = self._cluster.list(request.kind, request.namespace, request.name)
        except ToolFailure as failure:
            error = (
                not_found
                if named and failure.error.kind is ToolErrorKind.NOT_FOUND
                else failure.error
            )
            return empty.model_copy(update={"error": error})
        visible = _newest_first(request.kind, [o for o in objects if _visible(request.kind, o)])
        if named and not visible:
            return empty.model_copy(update={"error": not_found})
        summaries = [_SUMMARIZERS[request.kind](o) for o in visible[: request.max_items]]
        return empty.model_copy(
            update={
                request.kind: summaries,
                "total": len(visible),
                "truncated": len(visible) > request.max_items,
            }
        )
