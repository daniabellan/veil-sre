# Roadmap

Each phase leaves something usable on its own.

| Phase | Delivers |
|---|---|
| F1 · Lab and baseline | kind cluster with Prometheus, Loki, Tempo, Grafana and the OpenTelemetry Demo; 5 injectable faults with oracles and anti-cheat; read-only MCP tools; hand-written agent loop using a frontier model only; tracing to Langfuse; `make eval` with planted canaries. **Output: first numbers (root-cause accuracy, cost, leaks without the privacy gate).** |
| F2 · Privacy gate and routing | Local model (≤10 GB) behind vLLM; reversible pseudonymization; log compression; rule-based router; cascade vs. up-front routing. **Output: Pareto curve v1 (accuracy vs. cost vs. outbound tokens).** |
| F3 · Serious evaluation, memory, context | 15–20 scenarios; external benchmark if it runs on this hardware; calibrated judge for report clarity; incident memory; RAG over runbooks; prompt caching and compaction. |
| F4 · Distillation | Teacher labels from a large open model + manual review; QLoRA of a 3–8B model; AWQ quantization. **Output: cheaper and better local gate, measured.** |
| F5 · Production | Deployment to the home server (MicroK8s, Argo CD, GitOps); CI quality gate; fixes proposed as PRs with human approval; Grafana dashboards for cost, latency, routes and leaks. |

## Decision rule
No alternative projects are explored until F1 is done. At the end of F1, continue or close.
