# F1-05 · Read-only MCP tools

## Scope
- MCP server exposing:
  - `query_metrics` (PromQL, instant and range)
  - `query_logs` (LogQL)
  - `search_traces` / `get_trace`
  - `k8s_get` (pods, deployments, services, events)
- Limits on every tool: max rows, timeouts, truncation marked explicitly.
- Errors returned as structured Pydantic models, so the agent loop can recover from them.
- Kubernetes access through a read-only ServiceAccount whose RBAC excludes Secrets.

## Acceptance criteria
- [ ] Integration tests against the kind cluster for every tool.
- [ ] Test proving that reading a Secret fails at the RBAC level, not only in code.
- [ ] All inputs and outputs are Pydantic contracts.
