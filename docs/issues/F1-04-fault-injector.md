# F1-04 · Fault injector with oracle and anti-cheat

## Scope
- 5 scenarios based on the demo's flagd feature flags (check the flag names in the pinned demo version) and, if needed, Chaos Mesh.
- Scenario spec as YAML validated by a Pydantic model: opaque id, fault definition, oracle (faulty component, fault type, expected mitigation).
- CLI: `veil-inject start <id>` / `veil-inject stop <id>`.
- **Anti-cheat:** an OpenTelemetry Collector processor removes feature-flag attributes from spans and logs; scenario ids are opaque; flagd and the injector config are not reachable by any agent tool.
- Scenarios and oracles live in `eval/scenarios/` and are changed only in PRs that do not touch the system under test.

## Acceptance criteria
- [ ] Each scenario can be started and stopped reproducibly.
- [ ] Automated test proving that no feature-flag attribute reaches Tempo or Loki while a scenario is active.
- [ ] Oracle files validated by the schema in CI.
