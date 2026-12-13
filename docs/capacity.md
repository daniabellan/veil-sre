# Capacity: OpenTelemetry Demo + observability stack

How much CPU and memory the system under observation (the OpenTelemetry Demo shop) and
Veil's observability stack need, measured on the development machine. The goal is to know
whether everything fits on the deployment server next to the local model.

## TL;DR

| Component | Idle | Default load (5 users) | Heavy load (25 users) |
|---|---:|---:|---:|
| Shop, without load generator (peak memory) | 1.95 GiB | 1.95 GiB | 2.05 GiB |
| Load generator (peak memory) | — | 0.56 GiB | 1.48 GiB |
| Observability stack (peak memory) | 1.69 GiB | 2.00 GiB | 1.94 GiB |
| Kubernetes control plane, `kube-system` (peak memory) | 0.80 GiB | 0.80 GiB | 0.80 GiB |
| **CPU, all of the above (peak)** | **~0.6 cores** | **~0.95 cores** | **~2.2 cores** |

- **Memory is the constraint, CPU is not.** The shop uses ~2 GiB whether it receives
  traffic or not (JVM, .NET and Python runtimes, Kafka). Load barely moves it.
- **Plan for ~5 GiB of RAM** for shop + stack + control plane at the default load, plus
  ~1 GiB of node overhead (kubelet, containerd). The whole kind node used 7.4 GiB during
  the heavy-load test, load generator included.
- **The load generator is the heaviest single component.** At 25 users it saturates first:
  ~1.2 cores (its browser users run Chromium) and 1.5 GiB, and with the chart's 1500Mi limit it
  was OOMKilled. The shop itself never restarted.
- **Veil runs the load generator at 10 users, not the chart's 5** (see
  `deploy/helm/opentelemetry-demo/values.yaml`): at 5 users the per-order fault scenarios show
  their symptoms too faintly. Measured at 10 users with three faults active: load generator
  peak 0.98 GiB (33 % under the chart's 1500Mi limit) and ~0.4 cores; shop ~0.7 cores.
- **Kafka (~560 MiB) and Tempo (up to ~770 MiB) are the largest services.** They are the first
  candidates to tune if the server is short on memory.
- Every pod is still BestEffort (no requests). These numbers are the input for setting them.

## Setup

- Date: 2026-12-13. Development machine: kind single-node cluster on Docker Desktop (WSL2),
  24 vCPU and 62 GiB available to Docker, so nothing was constrained by the host.
- OpenTelemetry Demo chart `0.43.1` (app `3.2.0`), installed with `make demo` into namespace
  `shop`, all telemetry sent to the F1-02 stack. The demo's bundled backends and its LLM
  assistant (agent, chatbot, mcp) are disabled; see `deploy/helm/opentelemetry-demo/values.yaml`.
- Load generator: Locust with the demo's default mix (9 HTTP users : 1 browser user).
  "Users" are simulated concurrent shoppers, not requests per second.

## Method

`scripts/capacity.sh [WINDOW]` queries Prometheus (through Grafana) and prints one table per
namespace. The queries use the cAdvisor metrics that kube-prometheus-stack scrapes from the
kubelet, sampled every 30 s over the window:

```promql
# CPU (cores) per container: average and maximum over the window
avg_over_time(sum by (container) (rate(container_cpu_usage_seconds_total{namespace="shop",container!=""}[1m]))[15m:30s])
max_over_time(sum by (container) (rate(container_cpu_usage_seconds_total{namespace="shop",container!=""}[1m]))[15m:30s])

# Memory (working set) per container: maximum over the window
max_over_time(sum by (container) (container_memory_working_set_bytes{namespace="shop",container!=""})[15m:30s])

# Namespace totals: peak of the sum (not the sum of per-container peaks)
max_over_time(sum(rate(container_cpu_usage_seconds_total{namespace="shop",container!=""}[1m]))[15m:30s])
max_over_time(sum(container_memory_working_set_bytes{namespace="shop",container!=""})[15m:30s])
```

Memory is reported as the **peak** because a memory limit must cover the peak, not the
average. The working set is the memory the kernel counts against a container's limit.

Three 15-minute phases, each measured at its end with `scripts/capacity.sh 15m`:

| Phase | How | Locust at the end |
|---|---|---|
| Default load | demo as installed, 5 users | 5 users, ~1.3 req/s |
| Idle | `kubectl --context kind-veil -n shop scale deploy/load-generator --replicas=0` | — |
| Heavy load | load generator back to 1 replica, 25 users via Locust's API | 25 users, ~4.9 req/s |

Notes on the run:
- The first heavy-load attempt was invalid: the load generator was OOMKilled after 5 minutes
  at its 1500Mi limit and restarted with the default 5 users. `values-dev.yaml` raises its
  limit to 3Gi and the phase was repeated; no pod restarted in the repeated run.
- Locust reports ~6 % failed requests at 25 users. All of them are `POST /prompt` to the
  demo's LLM agent, which is disabled. Shop requests (cart, checkout, product pages) had
  0 failures.
- `opamp-server` was disabled during the first two phases (it logged connection errors in
  cart and product-catalog) and re-enabled before the heavy-load phase. It uses 4 MiB.

## Results

CPU in millicores (1000 m = 1 core), memory in MiB.

### Default load (5 users)

| Container (`shop`) | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| load-generator | 412 | 478 | 571 |
| kafka | 16 | 21 | 535 |
| fraud-detection | 6 | 14 | 247 |
| recommendation | 6 | 9 | 225 |
| ad | 3 | 4 | 193 |
| flagd-ui | 5 | 5 | 171 |
| accounting | 3 | 8 | 119 |
| frontend | 34 | 40 | 98 |
| payment | 5 | 6 | 81 |
| cart | 5 | 8 | 58 |
| astronomy-db | 12 | 15 | 57 |
| email | 2 | 2 | 55 |
| flagd | 6 | 7 | 52 |
| frontend-proxy | 20 | 23 | 46 |
| quote | 1 | 1 | 18 |
| checkout | 5 | 9 | 13 |
| product-catalog | 56 | 66 | 13 |
| shipping | 3 | 3 | 9 |
| image-provider | 2 | 2 | 6 |
| currency | 3 | 3 | 5 |
| valkey-cart | 1 | 1 | 4 |
| **Total (peak)** | | **705** | **2563** |

| Container (`observability`) | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| tempo | 23 | 47 | 769 |
| grafana | 16 | 26 | 346 |
| prometheus | 11 | 13 | 343 |
| loki | 20 | 26 | 156 |
| opentelemetry-collector | 41 | 45 | 107 |
| grafana sidecars (dashboards, datasources) | 0 | 1 | 180 |
| loki-sc-rules | 0 | 0 | 78 |
| kube-state-metrics | 1 | 1 | 29 |
| kube-prometheus-stack (operator) | 2 | 3 | 29 |
| config-reloader | 0 | 0 | 20 |
| node-exporter | 1 | 2 | 14 |
| **Total (peak)** | | **132** | **2043** |

### Idle (no load generator)

| Container (`shop`) | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| kafka | 13 | 21 | 543 |
| fraud-detection | 4 | 6 | 248 |
| recommendation | 1 | 3 | 223 |
| ad | 1 | 3 | 193 |
| flagd-ui | 4 | 5 | 171 |
| accounting | 2 | 2 | 127 |
| frontend | 3 | 25 | 97 |
| payment | 4 | 5 | 82 |
| cart | 1 | 4 | 55 |
| email | 2 | 2 | 55 |
| astronomy-db | 1 | 9 | 54 |
| flagd | 1 | 3 | 51 |
| frontend-proxy | 10 | 16 | 46 |
| quote | 0 | 0 | 18 |
| product-catalog | 3 | 31 | 13 |
| checkout | 2 | 3 | 12 |
| shipping | 2 | 2 | 9 |
| image-provider | 0 | 1 | 6 |
| currency | 1 | 2 | 5 |
| valkey-cart | 1 | 1 | 4 |
| **Total (peak)** | | **385** | **1993** |

| Container (`observability`) | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| tempo | 9 | 37 | 453 |
| grafana | 12 | 24 | 360 |
| prometheus | 11 | 14 | 354 |
| loki | 13 | 27 | 174 |
| opentelemetry-collector | 26 | 38 | 88 |
| grafana sidecars (dashboards, datasources) | 1 | 1 | 180 |
| loki-sc-rules | 0 | 0 | 78 |
| kube-prometheus-stack (operator) | 2 | 3 | 28 |
| kube-state-metrics | 1 | 1 | 25 |
| config-reloader | 0 | 0 | 19 |
| node-exporter | 1 | 2 | 14 |
| **Total (peak)** | | **112** | **1734** |

### Heavy load (25 users)

| Container (`shop`) | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| load-generator | 1240 | 1426 | 1519 |
| kafka | 11 | 13 | 566 |
| fraud-detection | 4 | 6 | 255 |
| recommendation | 7 | 17 | 249 |
| ad | 3 | 4 | 198 |
| flagd-ui | 4 | 5 | 171 |
| accounting | 2 | 4 | 148 |
| frontend | 92 | 108 | 108 |
| payment | 6 | 8 | 93 |
| cart | 13 | 14 | 62 |
| email | 3 | 3 | 56 |
| astronomy-db | 39 | 42 | 55 |
| flagd | 18 | 19 | 52 |
| frontend-proxy | 41 | 45 | 51 |
| quote | 1 | 2 | 21 |
| product-catalog | 180 | 201 | 16 |
| checkout | 18 | 27 | 13 |
| shipping | 3 | 4 | 10 |
| image-provider | 3 | 4 | 7 |
| currency | 5 | 5 | 5 |
| valkey-cart | 2 | 2 | 4 |
| opamp-server | 0 | 0 | 4 |
| **Total (peak)** | | **1864** | **3619** |

| Container (`observability`) | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| tempo | 39 | 95 | 592 |
| grafana | 20 | 24 | 378 |
| prometheus | 17 | 21 | 337 |
| loki | 28 | 32 | 270 |
| opentelemetry-collector | 59 | 66 | 112 |
| grafana sidecars (dashboards, datasources) | 1 | 1 | 180 |
| loki-sc-rules | 0 | 0 | 78 |
| kube-prometheus-stack (operator) | 2 | 3 | 29 |
| kube-state-metrics | 1 | 1 | 26 |
| config-reloader | 0 | 0 | 19 |
| node-exporter | 1 | 2 | 14 |
| **Total (peak)** | | **218** | **1982** |

### Kubernetes control plane (`kube-system`)

Measured over the 15 minutes after the heavy-load phase. It does not depend on the shop's load.

| Container | CPU avg | CPU max | Memory max |
|---|---:|---:|---:|
| kube-apiserver | 40 | 48 | 554 |
| etcd | 21 | 22 | 85 |
| kube-controller-manager | 13 | 14 | 74 |
| coredns | 20 | 22 | 45 |
| kube-scheduler | 5 | 6 | 31 |
| kube-proxy | 0 | 0 | 20 |
| kindnet-cni | 0 | 1 | 15 |
| **Total (peak)** | | **107** | **816** |

## Repeating the measurement on the server

The deployment server is measured by a human; agents do not connect to it. The same
commands and queries produce comparable tables. It needs Docker, kind, kubectl, Helm and
`python3` (see [SETUP.md](SETUP.md)).

1. Write down the server's CPU model, cores, total RAM and the RAM in use before starting
   (`nproc`, `free -h`). The local model's server must also run there: note its memory too.
2. From a clone of this repository:
   ```bash
   make cluster-up        # observability stack
   make demo              # the shop, with the default 5-user load
   ```
   Wait 20 minutes so the JVMs and caches warm up.
3. Default load: `scripts/capacity.sh 15m > capacity-server-default.md`
4. Idle: `kubectl --context kind-veil -n shop scale deploy/load-generator --replicas=0`,
   wait 15 minutes, then `scripts/capacity.sh 15m > capacity-server-idle.md`.
5. While it runs, check that nothing restarts:
   `kubectl --context kind-veil get pods -A | awk '$5 != "0"'`.
   A pod with restarts and `OOMKilled` (`kubectl describe pod`) means memory ran out.
6. `free -h` again at the end, then `make cluster-down`.

Do not run the 25-user test on the server: the load generator alone needs ~1.5 GiB and
1.2 cores at that load, which measures the generator rather than the shop.

## Fits on the server?

*To be filled in by the human after the one-off test.*

- [ ] **Yes**: the full demo and the stack fit next to the local model.
- [ ] **Reduced version**: it fits after trimming (candidates: Kafka-based services
      accounting and fraud-detection, shorter Tempo retention, no browser users in the load
      generator).
- [ ] **Smaller app**: the demo does not fit; use a smaller system under observation.

Server specs, measurements and decision:

> _pending_
