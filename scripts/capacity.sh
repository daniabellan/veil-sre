#!/usr/bin/env bash
# Capacity report: CPU and memory per container over a time window, from Prometheus.
#
#   scripts/capacity.sh [WINDOW]     e.g. scripts/capacity.sh 15m   (default 15m)
#
# Prints a Markdown table per namespace (shop, observability, kube-system) plus totals, ready to paste
# into docs/capacity.md. Queries go through Grafana's datasource proxy, like the smoke test.
# The PromQL lives here so the same measurement can be repeated on another machine.
set -euo pipefail

CONTEXT="kind-veil"
WINDOW="${1:-15m}"
GRAFANA_PORT="${GRAFANA_PORT:-3000}"
NAMESPACES=(shop observability kube-system)

# cAdvisor metrics scraped from the kubelet by kube-prometheus-stack.
# container!="" drops the pod-level aggregate series; rate() uses a 1m range so short
# bursts are visible, and the subquery samples it every 30s over the window.
q_cpu_avg() { echo "avg_over_time(sum by (container) (rate(container_cpu_usage_seconds_total{namespace=\"$1\",container!=\"\"}[1m]))[${WINDOW}:30s])"; }
q_cpu_max() { echo "max_over_time(sum by (container) (rate(container_cpu_usage_seconds_total{namespace=\"$1\",container!=\"\"}[1m]))[${WINDOW}:30s])"; }
q_mem_max() { echo "max_over_time(sum by (container) (container_memory_working_set_bytes{namespace=\"$1\",container!=\"\"})[${WINDOW}:30s])"; }
q_total_cpu_max() { echo "max_over_time(sum(rate(container_cpu_usage_seconds_total{namespace=\"$1\",container!=\"\"}[1m]))[${WINDOW}:30s])"; }
q_total_mem_max() { echo "max_over_time(sum(container_memory_working_set_bytes{namespace=\"$1\",container!=\"\"})[${WINDOW}:30s])"; }

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

query() {
  curl -fsS -G "http://127.0.0.1:${GRAFANA_PORT}/api/datasources/proxy/uid/prometheus/api/v1/query" \
    --data-urlencode "query=$1"
}

command -v python3 >/dev/null || die "python3 is required"
kubectl --context "${CONTEXT}" -n observability port-forward svc/kps-grafana "${GRAFANA_PORT}:80" >/dev/null 2>&1 &
PF_PID=$!
trap 'kill "${PF_PID}" 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do
  curl -fsS "http://127.0.0.1:${GRAFANA_PORT}/api/health" >/dev/null 2>&1 && break
  sleep 1
done

# Render one namespace as a Markdown table from five Prometheus responses (JSON in argv).
render() {
  python3 -I - "$@" <<'PY'
import json, sys

ns, avg, peak, mem, total_cpu, total_mem = sys.argv[1], *map(json.loads, sys.argv[2:])

def by_container(resp):
    return {r["metric"]["container"]: float(r["value"][1]) for r in resp["data"]["result"]}

def scalar(resp):
    result = resp["data"]["result"]
    return float(result[0]["value"][1]) if result else 0.0

a, c, m = by_container(avg), by_container(peak), by_container(mem)
print(f"\n### {ns}\n")
print("| Container | CPU avg (m) | CPU max (m) | Memory max (MiB) |")
print("|---|---:|---:|---:|")
for name in sorted(m, key=m.get, reverse=True):
    print(f"| {name} | {a.get(name, 0) * 1000:.0f} | {c.get(name, 0) * 1000:.0f} | {m[name] / 2**20:.0f} |")
print(f"| **Total (peak)** | | **{scalar(total_cpu) * 1000:.0f}** | **{scalar(total_mem) / 2**20:.0f}** |")
PY
}

echo "Window: last ${WINDOW}, sampled every 30s. CPU in millicores, memory (working set) in MiB."
echo "Totals are the peak of the namespace sum, not the sum of per-container peaks."
for ns in "${NAMESPACES[@]}"; do
  render "${ns}" \
    "$(query "$(q_cpu_avg "${ns}")")" \
    "$(query "$(q_cpu_max "${ns}")")" \
    "$(query "$(q_mem_max "${ns}")")" \
    "$(query "$(q_total_cpu_max "${ns}")")" \
    "$(query "$(q_total_mem_max "${ns}")")"
done
