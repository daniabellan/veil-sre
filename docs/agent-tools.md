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
| `query_metrics` | PromQL against Prometheus, over a range or at one instant | done |
| `query_logs` | LogQL against Loki, only logs of `shop` | done |
| `search_traces` | TraceQL against Tempo: id, root span, start and duration | done |
| `get_trace` | one trace's spans: parent, timing, status, attributes, events | done |

Every tool:

- is annotated `readOnlyHint: true`, `destructiveHint: false`;
- takes and returns Pydantic models, so MCP clients get an input and an output JSON schema;
- caps its output (see [Limits](#limits)), cuts long text with `...[truncated]`, and says what
  was left out in `total` / `truncated`;
- returns failures in an `error` field instead of raising:

| `error.kind` | Meaning | `retryable` |
|---|---|---|
| `invalid_input` | the arguments break the contract, the query has an error (the backend's message is included) or its reply is over 5 MB; fix it | no |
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

### Limits

| Tool | Output (default / max) | Time range (default / max) |
|---|---|---|
| `k8s_get` | 50 / 200 objects, text of 500 characters | – |
| `query_metrics` | 20 / 50 series, 60 points each | 30 min / 24 h |
| `query_logs` | 50 / 200 lines of 500 characters, or series as above | 30 min / 6 h |
| `search_traces` | 20 / 50 traces | 30 min / 6 h |
| `get_trace` | 100 / 200 spans; 30 attributes of 200 characters and 5 events each | – |

- Time is an optional `end` (default now) plus `lookback_minutes`. A fixed `end` makes a query
  repeatable.
- Series share one time grid (`first_time`, `step_seconds`, `values`) instead of a timestamp
  per point. The step grows with the range.
- For log lines and trace search, `total` is a lower bound when `truncated` is true: the
  backends stop at the limit and do not count the rest.
- When a trace is too long, spans with errors and then the slowest are kept. `events_dropped`
  counts the events left out of a span.
- `total` and `truncated` ignore hidden entries: if some took up part of a reply, a larger one
  is fetched.
- A range inside the query itself (`[30d]`) is not capped. The 10 s timeout and the 5 MB
  reply cap still apply.

### Not pseudonymised yet

These tools return telemetry as stored, including user ids and SQL text. The privacy gate must
process every result before it reaches a frontier model.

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
on GET. So the telemetry adapter (`adapters/service_proxy.py`) has five hardcoded query paths
and no method that takes one; a trace id, the only value that goes into a path, must be
hexadecimal. "Read-only" is enforced by the cluster for Kubernetes objects, and by Veil's code
for backend paths.

**Logs are limited to `shop`, also by code.** Loki stores the logs of every namespace.
`query_logs` adds `k8s_namespace_name="shop"` to each stream selector of the query. Syntax that
could hide a selector from that rewrite (comments, single quotes) is refused. Metrics are not
limited by namespace: node and cluster metrics are part of an investigation.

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
expires, so the telemetry tools also filter their output:

- series, log lines, spans, span events and trace matches that mention flagd are dropped, and
  so are log lines where a service admits its injected fault;
- children of a dropped span hang from its nearest visible ancestor, and `total` and the
  trace's duration only cover what is shown;
- label sets are removed from backend errors, which could otherwise quote hidden series.

Queries that name flagd are not refused, because refusing would reveal that something is hidden:
they run, and find nothing.

**The stores are the real barrier; the output filter is not.** It only catches hidden words that
appear verbatim in a result. A query can return data derived from hidden series without them: an
aggregate (`count(kube_pod_info{pod=~"fl.gd.*"})`), labels or text rewritten with `label_replace`,
`label_format` or `line_format`, a join on a hidden series, or TraceQL's structural operators. So
flagd data must never be stored, and an evaluation must not run while data older than the store
filters is still in retention (2 days in Prometheus and Loki, 24 h in
Tempo, in the dev cluster).

## Trade-offs

- **kubectl as a subprocess, not a Python Kubernetes client.** One dependency fewer, and it
  matches `veil-inject`. Each call costs a process start, which is small next
  to a model call.
- **Telemetry through the API server's service proxy.** One credential and one RBAC policy
  cover every backend, and the policy names the services the agent may reach. The proxy adds
  a hop and puts the API server on the query path; on the deployment server, in-cluster
  clients may switch to direct URLs once the proxy limits are enforced another way.
- **Direct HTTPS for telemetry, not `kubectl get --raw`.** kubectl replaces the backend's error
  text with "unknown reason", and the agent needs it to correct a query. It also allows one
  deadline for the whole reply and a size cap. The cost is a small TLS client that reads the
  agent's token from its kubeconfig.
- **Free-form queries, not fixed parameters.** They cover any investigation, at the price of
  syntax errors and of the LogQL rewrite above.
- **Hiding by name in the tools, not by the RBAC.** RBAC cannot filter list results by name.
  Moving flagd to its own namespace would make Kubernetes enforce it, but would change the
  system under test. The cost: a bug in the filter would show flagd's objects, though never
  its flags (those stay behind the ConfigMap rule).
