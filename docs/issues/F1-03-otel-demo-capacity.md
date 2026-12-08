# F1-03 · OpenTelemetry Demo and capacity measurement

## Scope
- Deploy the OpenTelemetry Demo with Helm (pinned version) into namespace `shop`, wired to the stack from F1-02.
- Load generator on.
- Measure CPU and RAM per service, idle and under load (Prometheus queries saved in the repo).
- Write `docs/capacity.md` with the numbers and the queries used.
- Prepare instructions for a one-off test on the deployment server. **The human runs that test**; agents do not connect to the server.

## Acceptance criteria
- [ ] Demo reachable and emitting metrics, logs and traces.
- [ ] `docs/capacity.md` with numbers from the development machine.
- [ ] Section "Fits on the server?" filled in by the human after the one-off test (yes / reduced version / smaller app).
