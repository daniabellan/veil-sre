"""KubectlFlagStore builds the right kubectl calls; kubectl itself is faked."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence

import pytest

from veil.adapters.kubectl_flag_store import KubectlFlagStore, run_kubectl
from veil.ports.flag_store import FlagDefinition

FLAG = {"state": "ENABLED", "variants": {"on": 1, "off": 0}, "defaultVariant": "off"}


def configmap(key: str, flags: dict[str, object]) -> str:
    return json.dumps({"data": {key: json.dumps({"flags": flags})}})


class FakeKubectl:
    def __init__(self, replies: dict[str, str]) -> None:
        self.replies = replies
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, args: Sequence[str], stdin: str | None) -> str:
        self.calls.append((list(args), stdin))
        for marker, reply in self.replies.items():
            if marker in args or any(marker in a for a in args):
                if reply == "FAIL":
                    raise subprocess.CalledProcessError(1, "kubectl")
                return reply
        return ""


def test_reads_base_flags_and_overrides() -> None:
    kubectl = FakeKubectl(
        {
            "flagd-config": configmap("demo.flagd.json", {"alpha": FLAG}),
            "flagd-overrides": configmap("flags.json", {}),
        }
    )
    store = KubectlFlagStore(runner=kubectl)
    assert store.base_flags()["alpha"].default_variant == "off"
    assert store.overrides() == {}
    assert kubectl.calls[0][0][:2] == ["-n", "shop"]


def test_writes_overrides_as_a_merge_patch() -> None:
    kubectl = FakeKubectl({})
    store = KubectlFlagStore(runner=kubectl)
    store.write_overrides({"alpha": FlagDefinition.model_validate(FLAG).with_default("on")})
    args, _ = kubectl.calls[0]
    assert args[:6] == ["-n", "shop", "patch", "configmap", "flagd-overrides", "--type"]
    document = json.loads(json.loads(args[-1])["data"]["flags.json"])
    assert document["flags"]["alpha"]["defaultVariant"] == "on"


def test_evaluates_through_the_service_proxy() -> None:
    kubectl = FakeKubectl({"--raw": json.dumps({"key": "alpha", "variant": "on"})})
    assert KubectlFlagStore(runner=kubectl).evaluate("alpha") == "on"
    args, stdin = kubectl.calls[0]
    assert args[2].endswith("/services/flagd:8016/proxy/ofrep/v1/evaluate/flags/alpha")
    assert stdin is not None
    assert json.loads(stdin)["context"]["targetingKey"]


def test_evaluation_failures_return_none() -> None:
    assert KubectlFlagStore(runner=FakeKubectl({"--raw": "FAIL"})).evaluate("alpha") is None
    assert KubectlFlagStore(runner=FakeKubectl({"--raw": "not json"})).evaluate("alpha") is None


def test_real_runner_pins_the_kind_context(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert run_kubectl(["get", "pods"], None) == "ok"
    assert seen[0][:3] == ["kubectl", "--context", "kind-veil"]
