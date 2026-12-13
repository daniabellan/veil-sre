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

Agent tools read Prometheus, Loki and Tempo. The collector processors
`filter/anticheat` and `transform/anticheat` (`deploy/helm/opentelemetry-collector/values.yaml`)
drop everything below before it is stored:

| Signal | Leak found in the demo | Rule |
|---|---|---|
| Traces | flagd's own spans (`resolveBoolean`, `flagd.evaluation.v2.Service/*`) | drop spans of service `flagd*` |
| Traces | client calls to flagd; frontend-proxy span `router flagservice egress` | drop spans named `flagd.*`, `*flagservice*`, `*ofrep*` or with `rpc.service=flagd.*` |
| Traces | span events `feature_flag.evaluation` and `feature_flag` with key and variant | drop span events named `feature_flag*` |
| Traces | attributes `feature_flag.*`, `demo.feature_flag.*` | delete matching keys |
| Logs | flagd and flagd-ui logs, including its init container printing the flag file | drop records of service or deployment `flagd*` |
| Logs | shipping logs `feature_flag_key="..."`; proxy access logs for `/flagservice/`; flagd provider logs in every service | drop records whose body matches `feature_flag\|flagd\|flagservice\|ofrep` |
| Logs | services confessing the fault: checkout "...extra Kafka messages for overload simulation", fraud-detection "Consumer processing delayed: sleeping 1000ms..." | drop records whose body matches `simulation\|sleeping N ms` |
| Metrics | `feature_flag_evaluation_*` (cart), labels `feature_flag_*` | drop metrics, delete matching keys |
| Metrics | `rpc_client_*{rpc_service="flagd..."}` | drop datapoints |
| Metrics | `kube_configmap_metadata_resource_version{configmap="flagd-overrides"}`, which jumps at the time of the fault | kube-state-metrics relabeling drops `configmap=flagd.*` |

`make test-integration` checks it end to end: it activates a fault for 2.5 minutes, then
searches the three stores for any of the above, and for any flag name in log lines. It also
checks that checkout telemetry still arrives, so that filters dropping everything cannot pass.

## Still open (for F1-05 agent tools)

- The Kubernetes API exposes the ConfigMaps `flagd-config` and `flagd-overrides`. Tools must
  not read ConfigMaps in namespace `shop`, or must exclude `flagd*`.
- The flagd UI is served by frontend-proxy at `/feature/`. No agent tool may make HTTP
  requests to the shop.
- The collector's own config describes these filters. Tools must not read the
  `observability` namespace's ConfigMaps.
- A flag key that a service logs without the words above would get through. The
  integration test searches for every flag name, so such a line would fail the test.
