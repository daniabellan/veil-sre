"""ClusterReader backed by kubectl with the agent's own read-only kubeconfig.

The kubeconfig holds a token for the ``veil-agent`` ServiceAccount (deploy/rbac), written by
``make agent-access``. It is passed explicitly on every call, so this adapter never falls back
to the developer's admin credentials: whatever the code asks, the RBAC decides.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from veil.domain.k8s import ResourceKind
from veil.domain.tool_errors import ToolError, ToolErrorKind, ToolFailure
from veil.ports.cluster_reader import JsonObject

DEFAULT_KUBECONFIG = Path(".veil/agent.kubeconfig")
REQUEST_TIMEOUT_S = 10

Runner = Callable[[Sequence[str]], str]
KUBECTL_UNAVAILABLE = "cannot run kubectl"
AGENT_USER = "system:serviceaccount:veil:veil-agent"


class KubectlError(Exception):
    def __init__(self, stderr: str) -> None:
        super().__init__(stderr)
        self.stderr = stderr


def run_kubectl(args: Sequence[str]) -> str:
    try:
        result = subprocess.run(
            ["kubectl", *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=REQUEST_TIMEOUT_S + 5,
        )
    except subprocess.TimeoutExpired as exc:
        raise KubectlError("context deadline exceeded") from exc
    except OSError as exc:  # kubectl missing or not executable
        raise KubectlError(f"{KUBECTL_UNAVAILABLE}: {exc}") from exc
    if result.returncode != 0:
        raise KubectlError(result.stderr.strip())
    return result.stdout


def classify(stderr: str) -> ToolError:
    """Map kubectl's error text to a structured error."""
    text = stderr.lower()
    if text.startswith(KUBECTL_UNAVAILABLE):
        # Retrying cannot install kubectl: the host needs fixing.
        return ToolError.of(ToolErrorKind.BACKEND_ERROR, stderr, retryable=False)
    if "unauthorized" in text or "must be logged in" in text:
        # The ServiceAccount token expired or was revoked; only a human can renew it.
        return ToolError.of(
            ToolErrorKind.UNAUTHENTICATED,
            "the agent's credentials are expired or invalid: run `make agent-access` to renew them",
        )
    if "forbidden" in text:
        kind = ToolErrorKind.FORBIDDEN
    elif "notfound" in text or "not found" in text:
        kind = ToolErrorKind.NOT_FOUND
    elif "deadline exceeded" in text or "timeout" in text or "timed out" in text:
        kind = ToolErrorKind.TIMEOUT
    else:
        kind = ToolErrorKind.BACKEND_ERROR
    return ToolError.of(kind, stderr.splitlines()[-1] if stderr else "kubectl failed")


class KubectlClusterReader:
    def __init__(self, kubeconfig: Path = DEFAULT_KUBECONFIG, runner: Runner = run_kubectl) -> None:
        self._kubeconfig = kubeconfig
        self._run = runner

    def list(self, kind: ResourceKind, namespace: str, name: str | None) -> list[JsonObject]:
        args = [
            "--kubeconfig",
            str(self._kubeconfig),
            f"--request-timeout={REQUEST_TIMEOUT_S}s",
            "-n",
            namespace,
            "get",
            kind,
        ]
        if name is not None:
            args += [f"--field-selector=involvedObject.name={name}"] if kind == "events" else [name]
        args += ["-o", "json"]
        try:
            document = json.loads(self._run(args))
        except KubectlError as exc:
            raise ToolFailure(classify(exc.stderr)) from exc
        except json.JSONDecodeError as exc:
            raise ToolFailure(ToolError.of(ToolErrorKind.BACKEND_ERROR, str(exc))) from exc
        items = document.get("items")
        return list(items) if isinstance(items, list) else [document]

    def whoami(self) -> str:
        """The identity the cluster sees for this kubeconfig (a SelfSubjectReview)."""
        args = ["--kubeconfig", str(self._kubeconfig), f"--request-timeout={REQUEST_TIMEOUT_S}s"]
        try:
            review = json.loads(self._run([*args, "auth", "whoami", "-o", "json"]))
        except KubectlError as exc:
            raise ToolFailure(classify(exc.stderr)) from exc
        return str(review.get("status", {}).get("userInfo", {}).get("username", ""))
