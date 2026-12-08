# F1-02 · Reproducible kind cluster with observability stack

## Scope
- `make cluster-up` / `make cluster-down` creating and destroying the kind cluster `veil` (context `kind-veil`).
- Helm installs with **pinned chart versions**: Prometheus + Grafana, Loki, Tempo, OpenTelemetry Collector.
- Values in `deploy/helm/values-dev.yaml` (a `values-server.yaml` will come in F5; keep charts environment-agnostic).
- Grafana datasources for metrics, logs and traces provisioned as code.

## Acceptance criteria
- [ ] Cluster up from zero with one command; record the time it takes in the PR.
- [ ] Grafana shows metrics, logs and traces from a small test workload.
- [ ] `make cluster-down` leaves no containers or volumes behind.
- [ ] Short section in the README on how to run it.
