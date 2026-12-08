# F1-07 · Agent tracing to Langfuse

## Scope
- Self-hosted Langfuse for development (Docker Compose inside the distro, or Helm in kind: justify the choice in the PR).
- OpenTelemetry spans per investigation, per step and per tool call, following the GenAI semantic conventions.
- Attributes on every model call: model, route, input/output tokens, cost.
- Cost table as versioned config, not hard-coded.

## Acceptance criteria
- [ ] One investigation visible in Langfuse as a single trace tree.
- [ ] Cost per investigation computed from the traces and checked against the provider's reported usage.
