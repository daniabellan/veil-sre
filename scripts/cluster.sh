#!/usr/bin/env bash
# Reproducible local cluster: kind + observability stack.
#
#   scripts/cluster.sh up      create the kind cluster (if missing) and install/upgrade the stack
#   scripts/cluster.sh down    delete the cluster and check nothing is left behind
#   scripts/cluster.sh smoke   send test traces, logs and metrics and check they reach Grafana
#   scripts/cluster.sh grafana port-forward Grafana to http://127.0.0.1:3000
#
# Every kubectl/helm call targets the kind-veil context explicitly. Never another one.
set -euo pipefail

CLUSTER="veil"
CONTEXT="kind-${CLUSTER}"
NAMESPACE="observability"
ENVIRONMENT="${VEIL_ENV:-dev}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HELM_DIR="${ROOT}/deploy/helm"
GRAFANA_PORT="${GRAFANA_PORT:-3000}"

# Pinned charts: release|chart|repository|version
CHARTS=(
  "kps|kube-prometheus-stack|https://prometheus-community.github.io/helm-charts|94.6.0"
  "loki|loki|https://grafana-community.github.io/helm-charts|21.6.6"
  "tempo|tempo|https://grafana-community.github.io/helm-charts|3.2.1"
  "otel-collector|opentelemetry-collector|https://open-telemetry.github.io/opentelemetry-helm-charts|0.184.3"
)

log() { printf '\033[1m==> %s\033[0m\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
k() { kubectl --context "${CONTEXT}" "$@"; }

require() {
  local tool
  for tool in "$@"; do
    command -v "${tool}" >/dev/null || die "${tool} is required (see docs/SETUP.md)"
  done
}

cluster_exists() { kind get clusters 2>/dev/null | grep -qx "${CLUSTER}"; }

cmd_up() {
  require kind kubectl helm docker
  local start=${SECONDS}

  if cluster_exists; then
    log "kind cluster '${CLUSTER}' already exists, reusing it"
  else
    log "Creating kind cluster '${CLUSTER}'"
    kind create cluster --config "${ROOT}/deploy/kind/cluster.yaml" --wait 120s
  fi
  k get nodes >/dev/null || die "context ${CONTEXT} is not reachable"

  k create namespace "${NAMESPACE}" --dry-run=client -o yaml | k apply -f - >/dev/null

  local entry release chart repo version values_dir
  for entry in "${CHARTS[@]}"; do
    IFS='|' read -r release chart repo version <<<"${entry}"
    values_dir="${HELM_DIR}/${chart}"
    log "Installing ${release} (${chart} ${version})"
    helm upgrade --install "${release}" "${chart}" \
      --kube-context "${CONTEXT}" \
      --namespace "${NAMESPACE}" \
      --repo "${repo}" \
      --version "${version}" \
      --values "${values_dir}/values.yaml" \
      --values "${values_dir}/values-${ENVIRONMENT}.yaml" \
      --wait \
      --timeout 10m
  done

  log "Stack ready in $((SECONDS - start))s. Grafana: make grafana"
}

cmd_down() {
  require kind docker
  if cluster_exists; then
    log "Deleting kind cluster '${CLUSTER}'"
    kind delete cluster --name "${CLUSTER}"
  else
    log "kind cluster '${CLUSTER}' does not exist"
  fi

  local label="io.x-k8s.kind.cluster=${CLUSTER}"
  local containers volumes
  containers="$(docker ps -aq --filter "label=${label}")"
  volumes="$(docker volume ls -q --filter "label=${label}")"
  [[ -z "${containers}" ]] || die "containers left behind: ${containers//$'\n'/ }"
  [[ -z "${volumes}" ]] || die "volumes left behind: ${volumes//$'\n'/ }"
  log "No containers or volumes left behind"
}

# Port-forward Grafana in the background; prints the PID. Caller must kill it.
start_grafana_forward() {
  # Call kubectl directly (not through k): $! must be kubectl's PID so the caller can kill it.
  kubectl --context "${CONTEXT}" -n "${NAMESPACE}" \
    port-forward svc/kps-grafana "${GRAFANA_PORT}:80" >/dev/null 2>&1 &
  local pid=$!
  local _
  for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${GRAFANA_PORT}/api/health" >/dev/null 2>&1; then
      echo "${pid}"
      return 0
    fi
    sleep 1
  done
  kill "${pid}" 2>/dev/null || true
  die "Grafana did not answer on 127.0.0.1:${GRAFANA_PORT}"
}

# Query a datasource through Grafana's proxy, so the check also proves the datasource works.
grafana_get() {
  curl -fsS -G "http://127.0.0.1:${GRAFANA_PORT}/api/datasources/proxy/uid/$1" "${@:2}"
}

# Match on the full response, not through a pipe: with pipefail, `curl | grep -q` can fail
# when grep exits early and curl gets SIGPIPE.
response_matches() {
  local pattern=$1 body
  shift
  body="$(grafana_get "$@")" || return 1
  [[ "${body}" == *"${pattern}"* ]]
}

# Retry a check until it succeeds: telemetry needs a few seconds to be ingested.
eventually() {
  local name=$1
  shift
  local _
  for _ in $(seq 1 24); do
    if "$@"; then
      log "${name}: OK"
      return 0
    fi
    sleep 5
  done
  die "${name}: no data reached Grafana"
}

has_metrics() {
  # Prometheus builds job as "<service.namespace>/<service.name>" for OTLP metrics, and the
  # collector's k8s_attributes processor sets service.namespace from the pod namespace.
  response_matches '"result":[{' \
    "prometheus/api/v1/query" --data-urlencode 'query=count({job="smoke/veil-smoke"})'
}

has_logs() {
  response_matches '"values":[[' \
    "loki/loki/api/v1/query_range" \
    --data-urlencode 'query={service_name="veil-smoke"}' --data-urlencode 'limit=1'
}

has_traces() {
  response_matches '"traceID"' \
    "tempo/api/search" --data-urlencode 'q={resource.service.name="veil-smoke"}'
}

cmd_smoke() {
  require kubectl curl
  k get nodes >/dev/null || die "cluster is not running: make cluster-up"

  log "Running telemetrygen jobs (traces, logs, metrics)"
  k delete namespace smoke --ignore-not-found --wait >/dev/null
  k apply -f "${ROOT}/deploy/smoke/telemetrygen.yaml" >/dev/null
  k -n smoke wait --for=condition=complete job --all --timeout=180s

  GRAFANA_PID="$(start_grafana_forward)"
  trap 'kill "${GRAFANA_PID:-}" 2>/dev/null || true' EXIT
  eventually "metrics (Prometheus)" has_metrics
  eventually "logs (Loki)" has_logs
  eventually "traces (Tempo)" has_traces
  log "Smoke test passed: metrics, logs and traces visible through Grafana"
}

cmd_grafana() {
  require kubectl
  log "Grafana on http://127.0.0.1:${GRAFANA_PORT} (Ctrl+C to stop)"
  k -n "${NAMESPACE}" port-forward svc/kps-grafana "${GRAFANA_PORT}:80"
}

case "${1:-}" in
  up) cmd_up ;;
  down) cmd_down ;;
  smoke) cmd_smoke ;;
  grafana) cmd_grafana ;;
  *) die "usage: $0 {up|down|smoke|grafana}" ;;
esac
