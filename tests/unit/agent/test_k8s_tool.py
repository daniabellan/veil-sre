"""k8s_get: summaries, hiding flagd, limits and structured errors. The cluster is faked."""

from __future__ import annotations

from typing import Any

from veil.agent.tools.k8s import K8sGetTool
from veil.domain.k8s import TRUNCATION_MARK, K8sGetInput, ResourceKind
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.ports.cluster_reader import JsonObject


def pod(name: str, **status: Any) -> JsonObject:
    return {"metadata": {"name": name, "labels": {"app": name}}, "status": status}


def event(obj: str, message: str, ts: str) -> JsonObject:
    return {
        "metadata": {"name": f"{obj}.1"},
        "type": "Warning",
        "reason": "Unhealthy",
        "involvedObject": {"kind": "Pod", "name": obj},
        "message": message,
        "count": 3,
        "lastTimestamp": ts,
    }


class FakeCluster:
    def __init__(self, objects: list[JsonObject] | None = None, fail: ToolError | None = None):
        self.objects = objects or []
        self.fail = fail
        self.calls: list[tuple[ResourceKind, str, str | None]] = []

    def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
        self.calls.append((kind, namespace, name))
        if self.fail:
            raise ToolFailure(self.fail)
        return self.objects


def test_pod_summary_shows_oom_and_restarts() -> None:
    email = pod(
        "email-1",
        phase="Running",
        containerStatuses=[
            {
                "ready": True,
                "restartCount": 2,
                "lastState": {"terminated": {"reason": "OOMKilled"}},
                "state": {"running": {}},
            }
        ],
    )
    result = K8sGetTool(FakeCluster([email])).run(K8sGetInput(kind="pods"))
    assert result.error is None
    (summary,) = result.pods
    assert (summary.ready, summary.restarts, summary.last_termination_reason) == (
        True,
        2,
        "OOMKilled",
    )


def test_deployment_summary_keeps_limits_but_not_env() -> None:
    deployment = {
        "metadata": {"name": "email"},
        "spec": {
            "replicas": 1,
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "email",
                            "image": "demo:email",
                            "env": [{"name": "SECRET_LOOKING", "value": "x"}],
                            "resources": {"limits": {"memory": "100Mi"}},
                        }
                    ]
                }
            },
        },
        "status": {"readyReplicas": 1, "availableReplicas": 1, "updatedReplicas": 1},
    }
    result = K8sGetTool(FakeCluster([deployment])).run(K8sGetInput(kind="deployments"))
    (summary,) = result.deployments
    assert summary.containers[0].limits == {"memory": "100Mi"}
    assert "SECRET_LOOKING" not in result.model_dump_json()


def test_flagd_is_invisible() -> None:
    objects = [pod("cart-1", phase="Running"), pod("flagd-7d9", phase="Running")]
    result = K8sGetTool(FakeCluster(objects)).run(K8sGetInput(kind="pods"))
    assert [p.name for p in result.pods] == ["cart-1"]
    assert result.total == 1


def test_events_about_flagd_or_mentioning_it_are_dropped() -> None:
    objects = [
        event("cart-1", "Readiness probe failed", "2026-12-13T10:00:00Z"),
        event("flagd-7d9", "Started container", "2026-12-13T10:01:00Z"),
        event("checkout-1", "pulling flagd-ui image", "2026-12-13T10:02:00Z"),
    ]
    result = K8sGetTool(FakeCluster(objects)).run(K8sGetInput(kind="events"))
    assert [e.object for e in result.events] == ["Pod/cart-1"]


def test_asking_for_flagd_by_name_looks_like_not_found() -> None:
    cluster = FakeCluster([pod("flagd", phase="Running")])
    result = K8sGetTool(cluster).run(K8sGetInput(kind="deployments", name="flagd"))
    assert result.error is not None
    assert result.error.kind is ToolErrorKind.NOT_FOUND
    assert cluster.calls == []  # never even asked the cluster


def test_events_newest_first_and_truncation_is_marked() -> None:
    objects = [event(f"cart-{i}", "x" * 900, f"2026-12-13T10:0{i}:00Z") for i in range(5)]
    result = K8sGetTool(FakeCluster(objects)).run(K8sGetInput(kind="events", max_items=2))
    assert [e.object for e in result.events] == ["Pod/cart-4", "Pod/cart-3"]
    assert (result.total, result.truncated) == (5, True)
    assert result.events[0].message.endswith(TRUNCATION_MARK)
    assert len(result.events[0].message) == 500


def test_backend_failure_becomes_a_structured_error() -> None:
    forbidden = ToolError.of(ToolErrorKind.FORBIDDEN, "secrets is forbidden")
    result = K8sGetTool(FakeCluster(fail=forbidden)).run(K8sGetInput(kind="pods"))
    assert result.error == forbidden
    assert result.error.retryable is False
    assert result.pods == []


def test_invalid_arguments_become_invalid_input() -> None:
    tool = K8sGetTool(FakeCluster())
    for arguments in (
        {"kind": "secrets"},
        {"kind": "pods", "namespace": "Shop!"},
        {"kind": "pods", "max_items": 10_000},
    ):
        result = tool.call(arguments)
        assert result.error is not None, arguments
        assert result.error.kind is ToolErrorKind.INVALID_INPUT
