"""k8s_get: summaries, hiding flagd, limits and structured errors. The cluster is faked."""

from __future__ import annotations

from typing import Any

import pytest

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


class RealisticCluster:
    """Behaves like kubectl: named lookups of missing objects fail with NotFound, events by
    name filter on the involved object, and one namespace is forbidden whatever is asked."""

    FORBIDDEN_NAMESPACE = "observability"

    def __init__(self) -> None:
        self.objects = {
            "pods": [pod("cart-1", phase="Running"), pod("flagd-7d9", phase="Running")],
            "deployments": [pod("cart"), pod("flagd")],
            "services": [pod("cart"), pod("flagd")],
            "events": [
                event("cart-1", "Readiness probe failed", "2026-12-13T10:00:00Z"),
                event("flagd", "Scaled up", "2026-12-13T10:01:00Z"),
            ],
        }

    def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
        if namespace == self.FORBIDDEN_NAMESPACE:
            raise ToolFailure(
                ToolError.of(
                    ToolErrorKind.FORBIDDEN,
                    f'Error from server (Forbidden): {kind} "{name}" is forbidden: User "x"',
                )
            )
        objects = self.objects[kind]
        if name is None:
            return objects
        if kind == "events":
            return [o for o in objects if o["involvedObject"]["name"] == name]
        found = [o for o in objects if o["metadata"]["name"] == name]
        if not found:
            raise ToolFailure(
                ToolError.of(
                    ToolErrorKind.NOT_FOUND,
                    f'Error from server (NotFound): {kind} "{name}" not found',
                )
            )
        return found


@pytest.mark.parametrize("kind", ["pods", "deployments", "services", "events"])
@pytest.mark.parametrize("namespace", ["shop", RealisticCluster.FORBIDDEN_NAMESPACE])
def test_hidden_objects_get_exactly_the_reply_of_missing_ones(
    kind: ResourceKind, namespace: str
) -> None:
    hidden = "flagd-7d9" if kind == "pods" else "flagd"
    tool = K8sGetTool(RealisticCluster())

    def reply(name: str) -> str:
        result = tool.run(K8sGetInput(kind=kind, namespace=namespace, name=name))
        return result.model_dump_json().replace(name, "<name>")

    assert reply(hidden) == reply("nope")


def test_named_lookups_of_missing_objects_use_one_normalised_message() -> None:
    result = K8sGetTool(RealisticCluster()).run(K8sGetInput(kind="deployments", name="nope"))
    assert result.error == ToolError.of(ToolErrorKind.NOT_FOUND, 'deployments "nope" not found')


def test_events_about_a_missing_or_hidden_object_are_an_empty_list() -> None:
    result = K8sGetTool(RealisticCluster()).run(K8sGetInput(kind="events", name="flagd"))
    assert (result.error, result.events, result.total) == (None, [], 0)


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


def summarize(**status: Any) -> Any:
    result = K8sGetTool(FakeCluster([pod("email-1", **status)])).run(K8sGetInput(kind="pods"))
    (summary,) = result.pods
    return summary


def test_a_first_oom_kill_still_in_the_current_state_is_reported() -> None:
    # Right after the first OOM kill, before the restart, the reason is only in state.
    summary = summarize(
        phase="Running",
        containerStatuses=[
            {"ready": False, "restartCount": 0, "state": {"terminated": {"reason": "OOMKilled"}}}
        ],
    )
    assert summary.last_termination_reason == "OOMKilled"


def test_the_current_termination_wins_over_the_previous_one() -> None:
    summary = summarize(
        phase="Running",
        containerStatuses=[
            {
                "ready": False,
                "restartCount": 1,
                "state": {"terminated": {"reason": "OOMKilled"}},
                "lastState": {"terminated": {"reason": "Unknown"}},
            }
        ],
    )
    assert summary.last_termination_reason == "OOMKilled"


def test_a_crash_looping_init_container_is_reported() -> None:
    summary = summarize(
        phase="Pending",
        initContainerStatuses=[
            {
                "ready": False,
                "restartCount": 4,
                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                "lastState": {"terminated": {"reason": "Error"}},
            }
        ],
        containerStatuses=[
            {"ready": False, "restartCount": 0, "state": {"waiting": {"reason": "PodInitializing"}}}
        ],
    )
    assert summary.waiting_reason == "CrashLoopBackOff"
    assert summary.last_termination_reason == "Error"
    assert summary.restarts == 4
    assert summary.ready is False


def test_init_containers_that_completed_normally_are_not_a_termination_reason() -> None:
    summary = summarize(
        phase="Running",
        initContainerStatuses=[
            {"ready": True, "restartCount": 0, "state": {"terminated": {"reason": "Completed"}}}
        ],
        containerStatuses=[{"ready": True, "restartCount": 0, "state": {"running": {}}}],
    )
    assert (summary.last_termination_reason, summary.waiting_reason, summary.ready) == (
        None,
        None,
        True,
    )


def test_deduplicated_events_report_their_series_count_and_time() -> None:
    repeated = event("cart-1", "Readiness probe failed", "2026-12-13T09:00:00Z")
    repeated.pop("count")
    repeated["series"] = {"count": 57, "lastObservedTime": "2026-12-13T11:30:00.000000Z"}
    newer_single = event("ad-1", "Started", "2026-12-13T11:00:00Z")
    result = K8sGetTool(FakeCluster([newer_single, repeated])).run(K8sGetInput(kind="events"))
    first = result.events[0]
    assert (first.object, first.count, first.last_seen) == (
        "Pod/cart-1",
        57,
        "2026-12-13T11:30:00.000000Z",
    )


def test_a_deployment_running_a_hidden_image_is_dropped() -> None:
    containers = [{"name": "sidecar", "image": "ghcr.io/open-feature/flagd:v1"}]
    deployment = {
        "metadata": {"name": "sidecar"},
        "spec": {"template": {"spec": {"containers": containers}}},
    }

    class OneDeployment:
        def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
            return [deployment]

    result = K8sGetTool(OneDeployment()).run(K8sGetInput(kind="deployments"))
    assert (result.deployments, result.total) == ([], 0)
