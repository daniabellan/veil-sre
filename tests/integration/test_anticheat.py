"""Anti-cheat, end to end: while a fault is active, nothing in Tempo, Loki or Prometheus
reveals a feature flag, its value or flagd itself.

Needs the kind-veil cluster with the stack and the demo (`make cluster-up demo`) and takes
about four minutes. Run it with `make test-integration`.
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.parse
from collections.abc import Iterator
from typing import Any

import pytest

from veil.adapters.kubectl_flag_store import KubectlFlagStore, run_kubectl
from veil.eval.injector import Injector
from veil.eval.scenario import FlagFault

pytestmark = pytest.mark.integration

# Flag evaluations leak with any fault active; this one also makes two services log their
# injected fault in plain text, which the filter must drop too.
FAULT = FlagFault(flag="kafkaQueueProblems", variant="1sec")
# Long enough for at least two metric exports (every 60 s) and for Tempo to index spans.
SOAK_S = 150

TEMPO = "/api/v1/namespaces/observability/services/tempo:3200/proxy"
LOKI = "/api/v1/namespaces/observability/services/loki:3100/proxy/loki/api/v1"
PROMETHEUS = "/api/v1/namespaces/observability/services/kps-prometheus:9090/proxy/api/v1"
# Keep in sync with filter/anticheat in deploy/helm/opentelemetry-collector/values.yaml.
LEAK = r"(?i)feature_flag|flagd|flagservice|ofrep|simulation|sleeping [0-9]+ ?ms"


def get(path: str, **params: str | int) -> Any:
    query = urllib.parse.urlencode(params)
    return json.loads(run_kubectl(["get", "--raw", f"{path}?{query}"], None))


@pytest.fixture(scope="module")
def window() -> Iterator[tuple[int, int, list[str]]]:
    """Activate the fault, let telemetry flow, and yield (start, end, flag names)."""
    try:
        run_kubectl(["get", "--raw", "/readyz"], None)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("kind-veil cluster is not reachable")
    store = KubectlFlagStore()
    injector = Injector(store)
    flags = sorted(store.base_flags())
    injector.start(FAULT)
    start = int(time.time())
    try:
        time.sleep(SOAK_S)
        yield start, int(time.time()), flags
    finally:
        injector.stop(FAULT)


def test_telemetry_still_flows(window: tuple[int, int, list[str]]) -> None:
    """Guards against a vacuous pass: the filters must not drop everything."""
    start, end, _ = window
    checkout = '{resource.service.name="checkout"}'
    traces = get(f"{TEMPO}/api/search", q=checkout, start=start, end=end)
    assert traces.get("traces"), "no checkout traces in the window"
    logs = get(f"{LOKI}/query_range", query='{k8s_namespace_name="shop"}', start=start * 10**9)
    assert logs["data"]["result"], "no shop logs in the window"
    metrics = get(f"{PROMETHEUS}/query", query='count({job="opentelemetry-demo/checkout"})')
    assert metrics["data"]["result"], "no checkout metrics"


@pytest.mark.parametrize("scope", ["resource", "span", "event"])
def test_no_flag_attributes_in_tempo(window: tuple[int, int, list[str]], scope: str) -> None:
    """Tag search answers per block, so blocks older than the window can add tags: confirm
    every suspicious tag against the spans of the window."""
    start, end, _ = window
    tags = get(f"{TEMPO}/api/v2/search/tags", scope=scope, start=start, end=end)
    suspects = [t for s in tags["scopes"] for t in s["tags"] if "feature_flag" in t.lower()]
    leaked = [
        tag
        for tag in suspects
        if get(f"{TEMPO}/api/search", q=f"{{{scope}.{tag} != nil}}", start=start, end=end).get(
            "traces"
        )
    ]
    assert leaked == []


@pytest.mark.parametrize(
    "traceql",
    [
        '{resource.service.name=~"flagd.*"}',
        '{name=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.rpc.service=~"flagd.*"}',
        '{event:name=~"feature_flag.*"}',
    ],
)
def test_no_flag_spans_in_tempo(window: tuple[int, int, list[str]], traceql: str) -> None:
    start, end, _ = window
    found = get(f"{TEMPO}/api/search", q=traceql, start=start, end=end, limit=5)
    assert found.get("traces", []) == []


def test_no_flag_mentions_in_loki(window: tuple[int, int, list[str]]) -> None:
    start, end, flags = window
    pattern = f"{LEAK}|{'|'.join(flags)}"
    logql = f'{{k8s_namespace_name=~".+"}} |~ "{pattern}"'
    found = get(f"{LOKI}/query_range", query=logql, start=start * 10**9, end=end * 10**9)
    lines = [v[1][:200] for r in found["data"]["result"] for v in r["values"]]
    assert lines == []


def test_no_flagd_streams_in_loki(window: tuple[int, int, list[str]]) -> None:
    start, end, _ = window
    logql = '{service_name=~"flagd.*"} or {k8s_deployment_name=~"flagd.*"}'
    found = [
        get(f"{LOKI}/query_range", query=q, start=start * 10**9, end=end * 10**9)
        for q in logql.split(" or ")
    ]
    assert [r for f in found for r in f["data"]["result"]] == []


@pytest.mark.parametrize(
    "selector",
    [
        '{__name__=~"feature_flag.*"}',
        '{feature_flag_key!=""}',
        '{feature_flag_result_variant!=""}',
        '{rpc_service=~"flagd.*"}',
        '{configmap=~"flagd.*"}',
        '{service_name=~"flagd.*"}',
    ],
)
def test_no_flag_series_in_prometheus(window: tuple[int, int, list[str]], selector: str) -> None:
    start, end, _ = window
    query = f"count(last_over_time({selector}[{end - start}s]))"
    found = get(f"{PROMETHEUS}/query", query=query, time=end)
    assert found["data"]["result"] == []
