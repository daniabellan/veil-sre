"""KubectlClusterReader: always the agent's kubeconfig, errors classified. kubectl is faked."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from veil.adapters.kubectl_cluster_reader import (
    AGENT_USER,
    KubectlClusterReader,
    KubectlError,
    classify,
    run_kubectl,
)
from veil.domain.tool_errors import ToolErrorKind, ToolFailure

KUBECONFIG = Path("/tmp/agent.kubeconfig")


class FakeKubectl:
    def __init__(self, reply: str = '{"items": []}', error: str | None = None) -> None:
        self.reply, self.error = reply, error
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> str:
        self.calls.append(list(args))
        if self.error is not None:
            raise KubectlError(self.error)
        return self.reply


def test_every_call_uses_the_agent_kubeconfig_and_a_timeout() -> None:
    kubectl = FakeKubectl()
    KubectlClusterReader(KUBECONFIG, kubectl).list("pods", "shop", None)
    (args,) = kubectl.calls
    assert args[:2] == ["--kubeconfig", str(KUBECONFIG)]
    assert any(a.startswith("--request-timeout=") for a in args)
    assert "--context" not in args


def test_events_by_name_filter_on_the_involved_object() -> None:
    kubectl = FakeKubectl()
    KubectlClusterReader(KUBECONFIG, kubectl).list("events", "shop", "cart-1")
    assert "--field-selector=involvedObject.name=cart-1" in kubectl.calls[0]


def test_single_object_is_returned_as_a_list() -> None:
    kubectl = FakeKubectl(json.dumps({"metadata": {"name": "cart"}}))
    objects = KubectlClusterReader(KUBECONFIG, kubectl).list("deployments", "shop", "cart")
    assert objects == [{"metadata": {"name": "cart"}}]


@pytest.mark.parametrize(
    ("stderr", "kind", "retryable"),
    [
        ('Error from server (Forbidden): secrets is forbidden: User "x"', "forbidden", False),
        ('Error from server (NotFound): deployments.apps "nope" not found', "not_found", False),
        ("Unable to connect to the server: context deadline exceeded", "timeout", True),
        ("error: connection refused", "backend_error", True),
        ("error: You must be logged in to the server (Unauthorized)", "unauthenticated", False),
    ],
)
def test_errors_are_classified(stderr: str, kind: str, retryable: bool) -> None:
    error = classify(stderr)
    assert (error.kind, error.retryable) == (ToolErrorKind(kind), retryable)


def test_kubectl_failure_raises_tool_failure() -> None:
    kubectl = FakeKubectl(error="Error from server (Forbidden): nope")
    with pytest.raises(ToolFailure) as caught:
        KubectlClusterReader(KUBECONFIG, kubectl).list("pods", "observability", None)
    assert caught.value.error.kind is ToolErrorKind.FORBIDDEN


def test_expired_credentials_say_how_to_renew_them() -> None:
    error = classify("error: You must be logged in to the server (Unauthorized)")
    assert "make agent-access" in error.message


def test_missing_kubectl_is_a_non_retryable_structured_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(KubectlError) as caught:
        run_kubectl(["version"])
    error = classify(caught.value.stderr)
    assert (error.kind, error.retryable) == (ToolErrorKind.BACKEND_ERROR, False)


def test_whoami_reads_the_identity_from_a_self_subject_review() -> None:
    review = {"status": {"userInfo": {"username": AGENT_USER}}}
    kubectl = FakeKubectl(json.dumps(review))
    assert KubectlClusterReader(KUBECONFIG, kubectl).whoami() == AGENT_USER
    assert kubectl.calls[0][:2] == ["--kubeconfig", str(KUBECONFIG)]
    assert "whoami" in kubectl.calls[0]
