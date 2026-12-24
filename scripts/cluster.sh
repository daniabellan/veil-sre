#!/usr/bin/env bash
# Reproducible local cluster: kind + observability stack.
#
#   scripts/cluster.sh up      create the kind cluster (if missing) and install/upgrade the stack
#   scripts/cluster.sh down    delete the cluster and check nothing is left behind
#   scripts/cluster.sh smoke   send test traces, logs and metrics and check they reach Grafana
#   scripts/cluster.sh grafana port-forward Grafana to http://127.0.0.1:3000
#   scripts/cluster.sh demo    install/upgrade the OpenTelemetry Demo (namespace shop) and check its telemetry
#   scripts/cluster.sh demo-down  uninstall the demo and delete its namespace
#   scripts/cluster.sh shop    port-forward the demo shop to http://127.0.0.1:8080
#   scripts/cluster.sh agent-access  apply the agent's read-only RBAC and write its kubeconfig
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
SHOP_PORT="${SHOP_PORT:-8080}"
DEMO_NAMESPACE="shop"
AGENT_KUBECONFIG="${VEIL_AGENT_KUBECONFIG:-${ROOT}/.veil/agent.kubeconfig}"
AGENT_TOKEN_TTL="${AGENT_TOKEN_TTL:-24h}"

# Pinned charts: release|chart|repository|version
CHARTS=(
  "kps|kube-prometheus-stack|https://prometheus-community.github.io/helm-charts|94.6.0"
  "loki|loki|https://grafana-community.github.io/helm-charts|21.6.6"
  "tempo|tempo|https://grafana-community.github.io/helm-charts|3.2.1"
  "otel-collector|opentelemetry-collector|https://open-telemetry.github.io/opentelemetry-helm-charts|0.184.3"
)
# The system under observation, installed separately (it is heavier than the stack).
DEMO_CHART="shop|opentelemetry-demo|https://open-telemetry.github.io/opentelemetry-helm-charts|0.43.1"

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

# flagd's second flag source (see deploy/helm/opentelemetry-demo/values.yaml). Created empty
# only if missing, and annotated so that Helm keeps it when an older release that owned it
# is upgraded: its content belongs to veil-inject and must survive reinstalls.
ensure_flag_overrides() {
  k create namespace "${DEMO_NAMESPACE}" --dry-run=client -o yaml | k apply -f - >/dev/null
  if ! k -n "${DEMO_NAMESPACE}" get configmap flagd-overrides >/dev/null 2>&1; then
    k -n "${DEMO_NAMESPACE}" create configmap flagd-overrides --from-literal=flags.json='{"flags": {}}'
  fi
  k -n "${DEMO_NAMESPACE}" annotate --overwrite configmap flagd-overrides \
    helm.sh/resource-policy=keep >/dev/null
}

# Install or upgrade one pinned chart ("release|chart|repository|version") into a namespace,
# with its environment-agnostic values plus the current environment's overrides.
# Extra arguments are passed to helm.
helm_install() {
  local namespace=$1 release chart repo version values_dir
  IFS='|' read -r release chart repo version <<<"$2"
  shift 2
  values_dir="${HELM_DIR}/${chart}"
  k create namespace "${namespace}" --dry-run=client -o yaml | k apply -f - >/dev/null
  log "Installing ${release} (${chart} ${version}) in ${namespace}"
  helm upgrade --install "${release}" "${chart}" \
    --kube-context "${CONTEXT}" \
    --namespace "${namespace}" \
    --repo "${repo}" \
    --version "${version}" \
    --values "${values_dir}/values.yaml" \
    --values "${values_dir}/values-${ENVIRONMENT}.yaml" \
    --wait \
    --timeout 15m \
    "$@"
}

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

  local entry
  for entry in "${CHARTS[@]}"; do
    helm_install "${NAMESPACE}" "${entry}"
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

# Demo signals. The demo's pods carry the annotation
# resource.opentelemetry.io/service.namespace=opentelemetry-demo, which k8s_attributes
# honours over the pod namespace, so the Prometheus job is "opentelemetry-demo/<service>".
demo_has_metrics() {
  response_matches '"result":[{' \
    "prometheus/api/v1/query" --data-urlencode 'query=count({job="opentelemetry-demo/frontend"})'
}

demo_has_logs() {
  response_matches '"values":[[' \
    "loki/loki/api/v1/query_range" \
    --data-urlencode 'query={k8s_namespace_name="shop"}' --data-urlencode 'limit=1'
}

demo_has_traces() {
  response_matches '"traceID"' \
    "tempo/api/search" --data-urlencode 'q={resource.service.name="frontend"}'
}

cmd_demo() {
  require kubectl helm curl
  k get nodes >/dev/null || die "cluster is not running: make cluster-up"
  local start=${SECONDS}
  ensure_flag_overrides
  # The demo chart's schema only allows httpGet probes, but cart speaks gRPC only and needs
  # a grpc readiness probe (see deploy/helm/opentelemetry-demo/values.yaml). Its templates
  # render any probe as given, so only the schema check is skipped.
  helm_install "${DEMO_NAMESPACE}" "${DEMO_CHART}" --skip-schema-validation
  # demo-down deletes the namespace and with it the agent's RoleBinding there.
  k apply -f "${ROOT}/deploy/rbac/veil-agent.yaml" >/dev/null
  log "Demo installed in $((SECONDS - start))s; checking its telemetry"

  GRAFANA_PID="$(start_grafana_forward)"
  trap 'kill "${GRAFANA_PID:-}" 2>/dev/null || true' EXIT
  eventually "demo metrics (Prometheus)" demo_has_metrics
  eventually "demo logs (Loki)" demo_has_logs
  eventually "demo traces (Tempo)" demo_has_traces
  log "Demo ready. Shop: make shop"
}

cmd_demo_down() {
  require kubectl helm
  log "Uninstalling the demo and deleting namespace ${DEMO_NAMESPACE}"
  helm uninstall shop --kube-context "${CONTEXT}" --namespace "${DEMO_NAMESPACE}" --ignore-not-found --wait
  k delete namespace "${DEMO_NAMESPACE}" --ignore-not-found --wait
}

cmd_shop() {
  require kubectl
  log "Shop on http://127.0.0.1:${SHOP_PORT} (load generator UI at /loadgen/; Ctrl+C to stop)"
  k -n "${DEMO_NAMESPACE}" port-forward svc/frontend-proxy "${SHOP_PORT}:8080"
}

cmd_grafana() {
  require kubectl
  log "Grafana on http://127.0.0.1:${GRAFANA_PORT} (Ctrl+C to stop)"
  k -n "${NAMESPACE}" port-forward svc/kps-grafana "${GRAFANA_PORT}:80"
}

# The agent's tools authenticate as the veil-agent ServiceAccount, never as the developer.
# The kubeconfig holds a short-lived token and is written with mode 600; it is never printed.
cmd_agent_access() {
  require kubectl
  k get namespace "${DEMO_NAMESPACE}" >/dev/null 2>&1 || die "namespace ${DEMO_NAMESPACE} missing: run make demo first"
  log "Applying the agent's read-only RBAC (deploy/rbac/veil-agent.yaml)"
  k apply -f "${ROOT}/deploy/rbac/veil-agent.yaml" >/dev/null
  local server ca token tmp
  server="$(k config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
  ca="$(k config view --minify --raw -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')"
  # Plain assignments, so set -e stops here if kubectl fails, before any file is touched.
  token="$(k -n veil create token veil-agent --duration "${AGENT_TOKEN_TTL}")"
  [[ -n "${server}" && -n "${ca}" && -n "${token}" ]] || die "could not read the cluster or create the agent token"
  # Only ever replace a kubeconfig this command wrote, never e.g. a developer's admin one.
  if [[ -e "${AGENT_KUBECONFIG}" ]] && ! grep -q '^  - name: veil-agent$' "${AGENT_KUBECONFIG}"; then
    die "${AGENT_KUBECONFIG} exists and is not an agent kubeconfig; refusing to overwrite it"
  fi
  mkdir -p "$(dirname "${AGENT_KUBECONFIG}")"
  # Write a new file (mktemp creates it with mode 600) and move it into place: an existing
  # kubeconfig is replaced only by a complete one, and never keeps looser permissions.
  tmp="$(mktemp "${AGENT_KUBECONFIG}.XXXXXX")"
  trap 'rm -f "${tmp:-}"; trap - RETURN' RETURN
  cat >"${tmp}" <<KUBECONFIG
apiVersion: v1
kind: Config
clusters:
  - name: ${CONTEXT}
    cluster:
      server: ${server}
      certificate-authority-data: ${ca}
users:
  - name: veil-agent
    user:
      token: ${token}
contexts:
  - name: ${CONTEXT}
    context:
      cluster: ${CONTEXT}
      user: veil-agent
      namespace: ${DEMO_NAMESPACE}
current-context: ${CONTEXT}
KUBECONFIG
  mv -f "${tmp}" "${AGENT_KUBECONFIG}"
  log "Agent kubeconfig written to ${AGENT_KUBECONFIG} (token valid ${AGENT_TOKEN_TTL})"
}

case "${1:-}" in
  up) cmd_up ;;
  down) cmd_down ;;
  smoke) cmd_smoke ;;
  grafana) cmd_grafana ;;
  demo) cmd_demo ;;
  demo-down) cmd_demo_down ;;
  shop) cmd_shop ;;
  agent-access) cmd_agent_access ;;
  *) die "usage: $0 {up|down|smoke|grafana|demo|demo-down|shop|agent-access}" ;;
esac
