# F1-07 · Agent tracing to MLflow

## Scope
- Self-hosted MLflow (3.6 or later, SQL backend store) for development (Docker Compose inside the distro, or Helm in kind: justify the choice in the PR).
- OpenTelemetry spans per investigation, per step and per tool call, following the GenAI semantic conventions.
- Instrument with the OpenTelemetry SDK, not MLflow's, so the backend stays replaceable.
- Export over OTLP/HTTP: MLflow does not accept OTLP/gRPC. Send these traces straight to MLflow, not to the cluster's collector, so the agent never finds its own traces in Tempo.
- Attributes on every model call: model, route, input/output tokens, cost.
- Cost table as versioned config, not hard-coded. Veil computes the cost: MLflow does not document cost tracking for spans received over OTLP.

## Why MLflow
One tool covers traces, evaluation runs (F1-08) and the model registry (F4). Trade-off: Langfuse, the previous choice, is more focused on LLM applications.

## Acceptance criteria
- [ ] One investigation visible in MLflow as a single trace tree.
- [ ] Cost per investigation computed from the traces and checked against the provider's reported usage.
