"""Anti-cheat, end to end: while a fault is active, nothing in Tempo, Loki or Prometheus
reveals a feature flag, its value or flagd itself.

Needs the kind-veil cluster with the stack and the demo (`make cluster-up demo`) and takes
about four minutes. Run it with `make test-integration`.
"""

from __future__ import annotations

import json
import re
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
# A label or attribute value that names flagd, its proxy route or its OFREP API. Keep in sync
# with the collector filter and the Prometheus relabelings in
# deploy/helm/kube-prometheus-stack/values.yaml.
FLAGD = r"(?i)flagd|flagservice|ofrep|feature_flag"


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


@pytest.mark.parametrize(
    "selector",
    [
        # Services whose calls to flagd are dropped keep their other spans and metrics.
        '{job="opentelemetry-demo/load-generator"}',
        '{job="opentelemetry-demo/cart"}',
        # Cluster metrics of the shop's pods, including init containers, still arrive.
        'kube_pod_info{namespace="shop"}',
        'kube_pod_init_container_info{namespace="shop"}',
        'container_memory_working_set_bytes{namespace="shop", container!=""}',
        'prober_probe_total{namespace="shop"}',
    ],
)
def test_shop_metrics_still_flow(window: tuple[int, int, list[str]], selector: str) -> None:
    start, end, _ = window
    query = f"count(last_over_time({selector}[{end - start}s]))"
    found = get(f"{PROMETHEUS}/query", query=query, time=end)
    assert found["data"]["result"], f"no series for {selector} in the window"


@pytest.mark.parametrize("service", ["cart", "load-generator", "frontend-proxy"])
def test_shop_traces_still_flow(window: tuple[int, int, list[str]], service: str) -> None:
    start, end, _ = window
    found = get(
        f"{TEMPO}/api/search", q=f'{{resource.service.name="{service}"}}', start=start, end=end
    )
    assert found.get("traces"), f"no {service} traces in the window"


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
        # Client and proxy spans that call flagd: the URL can include a flag key.
        '{span.server.address=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.url.full=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.http.url=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.http.host=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.net.peer.name=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.upstream_cluster=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{span.upstream_cluster.name=~"(?i).*(flagd|flagservice|ofrep).*"}',
        # Failed calls to flagd, whose error text names it.
        '{span.dns.error_message=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{statusMessage=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{event.exception.message=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{event.exception.stacktrace=~"(?i).*(flagd|flagservice|ofrep).*"}',
    ],
)
def test_no_flag_spans_in_tempo(window: tuple[int, int, list[str]], traceql: str) -> None:
    start, end, _ = window
    found = get(f"{TEMPO}/api/search", q=traceql, start=start, end=end, limit=5)
    assert found.get("traces", []) == []


@pytest.mark.parametrize("scope", ["resource", "span"])
def test_no_flagd_attribute_values_in_tempo(window: tuple[int, int, list[str]], scope: str) -> None:
    """Sweep every attribute of the window for a value that names flagd, so that a key not
    listed above cannot leak. Tag values answer per block too: confirm each suspect value."""
    start, end, _ = window
    tags = get(f"{TEMPO}/api/v2/search/tags", scope=scope, start=start, end=end)
    leaked = []
    for tag in sorted({t for s in tags["scopes"] for t in s["tags"]}):
        values = get(f"{TEMPO}/api/v2/search/tag/{scope}.{tag}/values", start=start, end=end)
        for value in values.get("tagValues", []):
            if value.get("type") != "string" or not re.search(FLAGD, value.get("value", "")):
                continue
            q = f"{{{scope}.{tag}={json.dumps(value.get('value', ''))}}}"
            if get(f"{TEMPO}/api/search", q=q, start=start, end=end, limit=1).get("traces"):
                leaked.append(f"{scope}.{tag}")
    assert sorted(set(leaked)) == []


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
        # Application metrics of calls to flagd.
        '{server_address=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{net_peer_name=~"(?i).*(flagd|flagservice|ofrep).*"}',
        '{http_host=~"(?i).*(flagd|flagservice|ofrep).*"}',
        # Cluster metrics of flagd's objects and of the init containers that wait for it.
        '{pod=~"flagd.*"}',
        '{container=~"(?i).*flagd.*"}',
        '{deployment=~"flagd.*"}',
        '{replicaset=~"flagd.*"}',
        '{service=~"flagd.*"}',
        '{image=~"(?i).*flagd.*"}',
        # Secret metadata.
        '{__name__=~"kube_secret_.*"}',
    ],
)
def test_no_flag_series_in_prometheus(window: tuple[int, int, list[str]], selector: str) -> None:
    start, end, _ = window
    query = f"count(last_over_time({selector}[{end - start}s]))"
    found = get(f"{PROMETHEUS}/query", query=query, time=end)
    assert found["data"]["result"] == []


def test_no_flagd_label_values_in_prometheus(window: tuple[int, int, list[str]]) -> None:
    """Sweep every label of the window for a value that names flagd, so that a label not
    listed above cannot leak. The label values API also answers from series that ended
    before the window: confirm each suspect value against the samples of the window."""
    start, end, _ = window
    names = get(f"{PROMETHEUS}/labels", start=start, end=end)["data"]
    leaked = []
    for name in names:
        values = get(f"{PROMETHEUS}/label/{name}/values", start=start, end=end)["data"]
        for value in values:
            if not re.search(FLAGD, value):
                continue
            selector = f"{{{name}={json.dumps(value)}}}"
            query = f"count(last_over_time({selector}[{end - start}s]))"
            if get(f"{PROMETHEUS}/query", query=query, time=end)["data"]["result"]:
                leaked.append(f"{name}={value}")
    assert leaked == []
