"""FlagStore backed by kubectl against the kind-veil cluster.

The demo's flags come from the ConfigMap ``flagd-config``; overrides go to
``flagd-overrides``, which flagd reads as a second source (see
deploy/helm/opentelemetry-demo/values.yaml). Flags are evaluated through flagd's OFREP API
via the Kubernetes API server's service proxy, so no port-forward is needed.

This adapter belongs to the evaluation harness. It must never be exposed to agent tools.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence

from pydantic import TypeAdapter

from veil.ports.flag_store import FlagDefinition

KUBE_CONTEXT = "kind-veil"
BASE_CONFIGMAP = "flagd-config"
BASE_KEY = "demo.flagd.json"
OVERRIDES_CONFIGMAP = "flagd-overrides"
OVERRIDES_KEY = "flags.json"

Runner = Callable[[Sequence[str], str | None], str]

_FLAGS = TypeAdapter(dict[str, FlagDefinition])


def run_kubectl(args: Sequence[str], stdin: str | None) -> str:
    result = subprocess.run(
        ["kubectl", "--context", KUBE_CONTEXT, *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return result.stdout


class KubectlFlagStore:
    def __init__(self, namespace: str = "shop", runner: Runner = run_kubectl) -> None:
        self._namespace = namespace
        self._run = runner

    def base_flags(self) -> dict[str, FlagDefinition]:
        return self._read(BASE_CONFIGMAP, BASE_KEY)

    def overrides(self) -> dict[str, FlagDefinition]:
        return self._read(OVERRIDES_CONFIGMAP, OVERRIDES_KEY)

    def write_overrides(self, flags: dict[str, FlagDefinition]) -> None:
        document = json.dumps({"flags": {name: f.to_json() for name, f in flags.items()}})
        patch = json.dumps({"data": {OVERRIDES_KEY: document}})
        self._run(
            ["-n", self._namespace, "patch", "configmap", OVERRIDES_CONFIGMAP,
             "--type", "merge", "-p", patch],
            None,
        )  # fmt: skip

    def evaluate(self, flag: str) -> str | None:
        path = (
            f"/api/v1/namespaces/{self._namespace}/services/flagd:8016/proxy"
            f"/ofrep/v1/evaluate/flags/{flag}"
        )
        body = json.dumps({"context": {"targetingKey": "veil-inject"}})
        try:
            out = self._run(["create", "--raw", path, "-f", "-"], body)
            variant = json.loads(out).get("variant")
        except (subprocess.CalledProcessError, ValueError, AttributeError):
            return None
        return variant if isinstance(variant, str) else None

    def _read(self, configmap: str, key: str) -> dict[str, FlagDefinition]:
        out = self._run(["-n", self._namespace, "get", "configmap", configmap, "-o", "json"], None)
        document = json.loads(json.loads(out)["data"][key])
        return _FLAGS.validate_python(document.get("flags", {}))
