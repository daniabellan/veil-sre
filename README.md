# veil-sre

Veil investigates infrastructure incidents in Kubernetes and explains them in plain language.
A local model pseudonymizes and compresses all telemetry before any call to a frontier model,
and fixes are proposed as pull requests, never applied directly.

See [docs/START_HERE.md](docs/START_HERE.md) for the map of the repo and
[docs/ROADMAP.md](docs/ROADMAP.md) for the phases.

## Development

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and the Infisical CLI
(one-time machine setup in [docs/SETUP.md](docs/SETUP.md)).

```bash
make setup   # install dependencies (uv.lock) and pre-commit hooks
make check   # ruff, mypy --strict, pytest: run before every PR
make help    # list all targets
```

`make eval` is a placeholder until F1-08.

## Local cluster

A kind cluster (`kind-veil`) with the observability stack the agent investigates:
Prometheus + Grafana (kube-prometheus-stack), Loki, Tempo and an OpenTelemetry Collector.
Requires Docker, kind, kubectl and Helm (see [docs/SETUP.md](docs/SETUP.md)).

```bash
make cluster-up      # create the cluster and install the stack (~3.5 min from zero)
make cluster-smoke   # send test traces, logs and metrics and check they reach Grafana
make grafana         # Grafana on http://127.0.0.1:3000 (anonymous admin, dev only)
make cluster-down    # delete the cluster; fails if containers or volumes are left behind
```

Workloads send OTLP to `otel-collector.observability.svc:4317` (gRPC) or `:4318` (HTTP).
The collector also tails every pod's logs. Chart versions are pinned in `scripts/cluster.sh`;
values live in `deploy/helm/<chart>/values.yaml` (shared) and `values-<env>.yaml` (`dev` today).
