# Agent tools

The agent investigates through read-only tools served over [MCP](https://modelcontextprotocol.io/)
by `veil-mcp`. The server speaks MCP over stdio, so the agent loop (F1-06) or any MCP client
starts it as a subprocess.

```bash
make agent-access      # apply the agent's RBAC and write .veil/agent.kubeconfig (24 h token)
uv run veil-mcp        # serve the tools over stdio
```

`veil-mcp` reads `VEIL_AGENT_KUBECONFIG`, default `.veil/agent.kubeconfig` relative to the
current directory. A client that starts it from elsewhere (an IDE, another repo) must set it
to an absolute path. At startup `veil-mcp` asks the cluster who that kubeconfig is
(`kubectl auth whoami`) and refuses to run unless it is `system:serviceaccount:veil:veil-agent`.
`make agent-access` likewise refuses to overwrite a file that is not an agent kubeconfig.

## Tools

| Tool | Reads | Status |
|---|---|---|
| `k8s_get` | pods, deployments, services and events in a namespace (default `shop`) | done |
| `query_metrics` | PromQL, instant and range | next PR |
| `query_logs` | LogQL | next PR |
| `search_traces` / `get_trace` | Tempo | next PR |

Every tool:

- is annotated `readOnlyHint: true`, `destructiveHint: false`;
- takes and returns Pydantic models, so MCP clients get an input and an output JSON schema;
- caps its output: `max_items` (default 50, at most 200), long text cut with
  `...[truncated]`, and `total` / `truncated` fields saying what was left out;
- returns failures in an `error` field instead of raising:

| `error.kind` | Meaning | `retryable` |
|---|---|---|
| `invalid_input` | the arguments break the contract; fix them | no |
| `not_found` | the object does not exist, or is hidden from the agent | no |
| `forbidden` | outside the agent's RBAC | no |
| `unauthenticated` | the agent's token expired; a human runs `make agent-access` | no |
| `timeout` | the backend took longer than 10 s; narrow the query | yes |
| `backend_error` | the backend failed | yes |

Arguments that do not even match the tool's JSON schema (e.g. `kind: "secrets"`) are
rejected by the MCP SDK before the tool runs, as a plain MCP error result.

`k8s_get` returns summaries, not raw objects: phase, readiness, restarts and last termination
reason for pods; replicas, images, requests and limits for deployments. It leaves out env
vars, args and annotations, which waste context and are where configuration secrets tend to
hide.

## Access: what the cluster enforces

The tools authenticate as the ServiceAccount `veil/veil-agent`
([`deploy/rbac/veil-agent.yaml`](../deploy/rbac/veil-agent.yaml)), never as the developer:
the adapter passes `--kubeconfig .veil/agent.kubeconfig` on every call, and `veil-mcp`
refuses to start without it.

| The agent can | The agent cannot (the API server refuses) |
|---|---|
| get/list/watch pods, services, events, deployments, replicasets in `shop` | read Secrets or ConfigMaps in any namespace |
| proxy GETs to `kps-prometheus:9090`, `loki:3100`, `tempo:3200` | create, update, patch, delete or scale anything |
| | read pod logs, exec into pods, read other namespaces |
| | proxy to any other service (the shop, flagd, Grafana) |

`tests/integration/test_agent_access.py` checks each row with `kubectl` and the agent's
kubeconfig, outside Veil's code: if a tool had a bug, the cluster would still refuse.

**What the RBAC does not cover.** For the service proxy, RBAC restricts the verb (`get`) and
the service, not the path. A GET can reach any path of the three backends, and GET is not
always read-only: Loki also serves admin handlers such as `/flush` and `/ingester/shutdown`
on GET. No tool uses the proxy yet; the telemetry tools must call fixed query paths only, and
never discovery or status endpoints. Until then, "read-only" holds for Kubernetes objects,
not for every backend path.

## Anti-cheat: flagd is invisible

flagd injects the evaluation faults ([fault-injection.md](fault-injection.md)). The RBAC
already blocks its ConfigMaps and its API, but its pod, service, deployment and events are
ordinary objects in `shop`. `k8s_get` asks the cluster as usual and then drops any object
whose name, labels or (for events) message mention flagd. A hidden object gets exactly the
reply of a missing one: the same `not_found` for a named lookup, an empty list for events,
and `forbidden` where the namespace is forbidden anyway. The agent cannot confirm it exists.

This is enforced by the tool's code, not the cluster. In the telemetry stores it is enforced
at write time instead: the collector and Prometheus drop flagd series and spans (see
[fault-injection.md](fault-injection.md)). Data written before that fix stays until retention
expires, so the telemetry tools will also filter their output.

## Trade-offs

- **kubectl as a subprocess, not a Python Kubernetes client.** One dependency fewer, and it
  matches `veil-inject`. Each call costs a process start, which is small next
  to a model call.
- **Telemetry through the API server's service proxy.** One credential and one RBAC policy
  cover every backend, and the policy names the services the agent may reach. The proxy adds
  a hop and puts the API server on the query path; on the deployment server, in-cluster
  clients may switch to direct URLs once the proxy limits are enforced another way.
- **Hiding by name in the tools, not by the RBAC.** RBAC cannot filter list results by name.
  Moving flagd to its own namespace would make Kubernetes enforce it, but would change the
  system under test. The cost: a bug in the filter would show flagd's objects, though never
  its flags (those stay behind the ConfigMap rule).
