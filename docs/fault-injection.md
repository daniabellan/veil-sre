# Fault injection and anti-cheat

Faults are injected into the demo shop through its [flagd](https://flagd.dev/) feature flags.
A scenario (`eval/scenarios/<id>.yaml`) names the flag and variant to switch on, and the
oracle the investigation is graded against. Scenarios and oracles change only in PRs that
do not touch the system under test.

## Running a scenario

```bash
uv run veil-inject start sc-xxxxxx   # waits until flagd serves the fault
uv run veil-inject stop sc-xxxxxx    # waits until flagd serves the demo's default again
uv run veil-inject reset             # restore every flag, e.g. after an interrupted run
```

Output never names the flag: whoever starts a scenario may be the one investigating it.
Only one fault can be active at a time.

## How it works

flagd reads two flag sources. The first is the demo's own file, which the flagd UI edits.
The second is the ConfigMap `flagd-overrides`, mounted as a directory so that updates reach
the pod. A flag defined in the second source wins. `veil-inject` patches that ConfigMap and
flagd reloads it in place. No pod restarts, so no Kubernetes event marks the time of the fault.

| Behaviour | Consequence |
|---|---|
| The kubelet syncs ConfigMap updates every ~1 min | A fault takes 20–60 s to apply; start and stop poll flagd's OFREP API until it does |
| A flag removed from the source that last defined it disappears from flagd | `stop` writes the demo's definition back instead of deleting the override |
| Helm would reset `flagd-overrides` on every upgrade, and Helm 4's server-side apply conflicts with `veil-inject`'s patches | Helm does not own it: `scripts/cluster.sh` creates it empty if missing (annotated `helm.sh/resource-policy: keep`) and `veil-inject` is its only writer |

## Demo changes the scenarios rely on

- **cart readiness probe.** The chart defines no probes, so the `failedReadinessProbe` flag
  only failed a health check nothing queried. cart now has a gRPC readiness probe: with the
  flag on, the pod turns NotReady, leaves the Service's endpoints and the frontend fails, as
  in a real readiness failure. The chart's schema only allows `httpGet` probes and cart only
  speaks gRPC, so `make demo` installs the chart with `--skip-schema-validation`.

## What the anti-cheat filter removes

Agent tools read Prometheus, Loki and Tempo. Everything below is dropped before it is
stored, in two places: the collector processors `filter/anticheat` and `transform/anticheat`
(`deploy/helm/opentelemetry-collector/values.yaml`) for the telemetry the shop sends over
OTLP, and scrape-time relabelings (`deploy/helm/kube-prometheus-stack/values.yaml`) for the
cluster metrics Prometheus scrapes itself.

| Signal | Leak found in the demo | Rule |
|---|---|---|
| Traces | flagd's own spans (`resolveBoolean`, `flagd.evaluation.v2.Service/*`) | drop spans of service `flagd*` |
| Traces | client calls to flagd; frontend-proxy span `router flagservice egress` | drop spans named `flagd.*`, `*flagservice*`, `*ofrep*` or with `rpc.service=flagd.*` |
| Traces | client and proxy spans that call flagd (cart, checkout, load-generator, frontend-web, frontend-proxy); some URLs include a flag key | drop spans whose `server.address`, `url.full`, `http.url`, `http.host`, `net.peer.name`, `upstream_cluster` or `upstream_cluster.name` matches `flagd\|flagservice\|ofrep` |
| Traces | failed calls to flagd, such as payment's DNS lookup while the cluster starts (`getaddrinfo EAI_AGAIN flagd`) | drop spans whose `dns.error_message` or status message matches `flagd\|flagservice\|ofrep`, and span events whose `exception.message` or `exception.stacktrace` does |
| Traces | span events `feature_flag.evaluation` and `feature_flag` with key and variant | drop span events named `feature_flag*` |
| Traces | attributes `feature_flag.*`, `demo.feature_flag.*` | delete matching keys |
| Logs | flagd and flagd-ui logs, including its init container printing the flag file | drop records of service or deployment `flagd*` |
| Logs | shipping logs `feature_flag_key="..."`; proxy access logs for `/flagservice/`; flagd provider logs in every service | drop records whose body matches `feature_flag\|flagd\|flagservice\|ofrep` |
| Logs | services confessing the fault: checkout "...extra Kafka messages for overload simulation", fraud-detection "Consumer processing delayed: sleeping 1000ms..." | drop records whose body matches `simulation\|sleeping N ms` |
| Metrics | `feature_flag_evaluation_*` (cart), labels `feature_flag_*` | drop metrics, delete matching keys |
| Metrics | `rpc_client_*{rpc_service="flagd..."}` | drop datapoints |
| Metrics | HTTP client metrics of calls to flagd: `server_address` (checkout), `net_peer_name` and `http_host` (load-generator) | drop datapoints whose `server.address`, `url.full`, `http.url`, `http.host` or `net.peer.name` matches `flagd\|flagservice\|ofrep` |
| Metrics | kube-state-metrics and kubelet (cAdvisor, probes) series of flagd's pods, containers, deployment, replicasets, service, endpoints and images; `kube_configmap_metadata_resource_version{configmap="flagd-overrides"}`, which jumps at the time of the fault; the `wait-for-flagd` init container in other services' pods. Filtering query output would not be enough: `count(kube_pod_info{pod=~"flagd.*"})` answers with no labels | scrape-time relabeling drops series where any of `pod`, `container`, `deployment`, `replicaset`, `service`, `endpoint`, `endpointslice`, `targetref_name`, `owner_name`, `created_by_name`, `configmap`, `image`, `image_spec`, `image_id` or `port_name` matches `flagd\|flagservice\|ofrep`. Recording rules built on them stop with them |
| Metrics | `kube_secret_*`, which exposes Secret names, types, labels and annotations | kube-state-metrics relabeling drops them |

`make test-integration` checks it end to end: it activates a fault for 2.5 minutes, then
searches the three stores for any of the above, and for any flag name in log lines. It also
sweeps every Tempo attribute value and every Prometheus label value of the window for a
reference to flagd, so that an attribute or label missing from the rules above fails the
test. It checks that the shop's traces, application metrics and cluster metrics still arrive,
so that filters dropping everything cannot pass.

Notes on changing these rules:

- Data stored before a rule changes stays until retention expires (in dev, 2 days in
  Prometheus and Loki, 24 h in Tempo).
  Recording rules with 5-minute windows keep producing flagd series for up to 5 minutes after
  a relabeling change. Check a fix with queries that start after that.
- Helm replaces lists instead of merging them, so the kubelet relabelings repeat the chart's
  defaults. Keep them in sync when the pinned kube-prometheus-stack version changes.
- The kubelet `/metrics/resource` endpoint is disabled. Enabling it needs the same
  relabeling.

## Still open (for F1-05 agent tools)

- The Kubernetes API exposes the ConfigMaps `flagd-config` and `flagd-overrides`. Tools must
  not read ConfigMaps in namespace `shop`, or must exclude `flagd*`.
- The flagd UI is served by frontend-proxy at `/feature/`. No agent tool may make HTTP
  requests to the shop.
- The collector's own config describes these filters. Tools must not read the
  `observability` namespace's ConfigMaps.
- A flag key that a service logs without the words above would get through. The
  integration test searches for every flag name, so such a line would fail the test.
