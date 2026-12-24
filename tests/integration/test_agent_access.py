"""The agent's access to kind-veil (F1-05), with the real veil-agent ServiceAccount.

The RBAC checks call kubectl with the agent's kubeconfig directly, bypassing Veil's code:
they prove the cluster itself refuses Secrets, ConfigMaps and writes, so a bug in a tool
could not leak them. Needs `make cluster-up demo agent-access` (`make test-integration`
runs agent-access first).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters

from veil.adapters.kubectl_cluster_reader import DEFAULT_KUBECONFIG, KubectlClusterReader
from veil.agent.tools.k8s import K8sGetTool
from veil.domain.k8s import K8sGetInput, ResourceKind
from veil.domain.tool_errors import ToolErrorKind

pytestmark = pytest.mark.integration

KUBECONFIG = Path(os.environ.get("VEIL_AGENT_KUBECONFIG", str(DEFAULT_KUBECONFIG)))
PROXY = "/api/v1/namespaces/{ns}/services/{svc}/proxy/{path}"


@pytest.fixture(scope="module", autouse=True)
def agent_kubeconfig() -> None:
    if not KUBECONFIG.is_file():
        pytest.fail(f"{KUBECONFIG} missing: run `make agent-access`")


def as_agent(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["kubectl", "--kubeconfig", str(KUBECONFIG), "--request-timeout=15s", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def assert_forbidden(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode != 0, result.stdout[:200]
    assert "forbidden" in result.stderr.lower(), result.stderr
    # Refused as the agent, not as some other identity a broken kubeconfig might carry.
    assert "system:serviceaccount:veil:veil-agent" in result.stderr, result.stderr


@pytest.mark.parametrize("namespace", ["shop", "observability", "veil", "kube-system"])
def test_reading_secrets_is_forbidden_by_rbac(namespace: str) -> None:
    assert_forbidden(as_agent("-n", namespace, "get", "secrets"))


def test_reading_a_named_secret_is_forbidden_by_rbac() -> None:
    assert_forbidden(as_agent("-n", "veil", "get", "secret", "any-name"))


def test_reading_configmaps_is_forbidden_by_rbac() -> None:
    # flagd's flags live in ConfigMaps in shop.
    assert_forbidden(as_agent("-n", "shop", "get", "configmaps"))


@pytest.mark.parametrize(
    "args",
    [
        ["-n", "shop", "delete", "pod", "--all", "--dry-run=server"],
        ["-n", "shop", "scale", "deployment", "cart", "--replicas=0", "--dry-run=server"],
        ["-n", "shop", "annotate", "deployment", "cart", "veil=x", "--dry-run=server"],
    ],
)
def test_writes_are_forbidden_by_rbac(args: list[str]) -> None:
    assert_forbidden(as_agent(*args))


def test_pod_logs_and_exec_are_forbidden_by_rbac() -> None:
    pod = as_agent("-n", "shop", "get", "pods", "-o", "name").stdout.split()[0]
    assert_forbidden(as_agent("-n", "shop", "logs", pod, "--tail=1"))
    assert_forbidden(as_agent("-n", "shop", "exec", pod, "--", "true"))


def test_other_namespaces_are_not_readable() -> None:
    assert_forbidden(as_agent("-n", "observability", "get", "pods"))


@pytest.mark.parametrize(
    ("ns", "svc", "path"),
    [
        ("observability", "kps-prometheus:9090", "-/ready"),
        ("observability", "loki:3100", "ready"),
        ("observability", "tempo:3200", "ready"),
    ],
)
def test_the_telemetry_backends_are_reachable(ns: str, svc: str, path: str) -> None:
    result = as_agent("get", "--raw", PROXY.format(ns=ns, svc=svc, path=path))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("ns", "svc", "path"),
    [
        ("shop", "flagd:8016", "ofrep/v1/evaluate/flags"),
        ("shop", "frontend-proxy:8080", ""),
        ("observability", "kps-grafana:80", "api/health"),
    ],
)
def test_no_other_service_is_reachable_through_the_proxy(ns: str, svc: str, path: str) -> None:
    assert_forbidden(as_agent("get", "--raw", PROXY.format(ns=ns, svc=svc, path=path)))


@pytest.mark.parametrize("kind", ["pods", "deployments", "services", "events"])
def test_k8s_get_reads_every_kind_and_never_shows_flagd(kind: ResourceKind) -> None:
    result = K8sGetTool(KubectlClusterReader(KUBECONFIG)).run(K8sGetInput(kind=kind, max_items=200))
    assert result.error is None, result.error
    if kind != "events":  # the shop may be quiet
        assert result.total > 0
    assert "flagd" not in result.model_dump_json().lower()


def test_k8s_get_reports_forbidden_namespaces_as_structured_errors() -> None:
    result = K8sGetTool(KubectlClusterReader(KUBECONFIG)).run(
        K8sGetInput(kind="pods", namespace="observability")
    )
    assert result.error is not None
    assert result.error.kind is ToolErrorKind.FORBIDDEN


def test_veil_mcp_serves_k8s_get_over_stdio() -> None:
    server = StdioServerParameters(
        command="uv",
        args=["run", "--quiet", "veil-mcp"],
        env={**os.environ, "VEIL_AGENT_KUBECONFIG": str(KUBECONFIG.resolve())},
    )

    async def call() -> Any:
        async with Client(server) as client:
            return await client.call_tool("k8s_get", {"kind": "deployments"})

    result = asyncio.run(call())
    assert result.is_error is False
    names = {d["name"] for d in result.structured_content["deployments"]}
    assert {"cart", "checkout", "payment"} <= names
    assert "flagd" not in names


@pytest.mark.parametrize("kind", ["pods", "deployments", "services", "events"])
@pytest.mark.parametrize("namespace", ["shop", "observability"])
def test_flagd_gets_exactly_the_reply_of_a_missing_object(
    kind: ResourceKind, namespace: str
) -> None:
    tool = K8sGetTool(KubectlClusterReader(KUBECONFIG))
    hidden = "flagd"
    if kind == "pods" and namespace == "shop":
        pods = as_agent("-n", "shop", "get", "pods", "-o", "name").stdout.split()
        hidden = next(p.split("/")[1] for p in pods if "flagd" in p)

    def reply(name: str) -> str:
        result = tool.run(K8sGetInput(kind=kind, namespace=namespace, name=name))
        return result.model_dump_json().replace(name, "<name>")

    assert reply(hidden) == reply("veil-no-such-object")
