# F1-08 · Evaluation harness, canaries and baseline (metrics are a MANUAL ZONE)

**The human writes `src/veil/eval/metrics/`.** Agents may build the runner, the canary planting and the reporting.

## Scope
- `make eval`: optionally recreate the cluster; for each scenario × N repetitions (N ≥ 3): inject → wait → run agent → collect report and trace → stop.
- Canaries: unique fake secrets planted in logs, environment variables and ConfigMaps; a leak detector scans every outbound payload to model providers.
- Results as JSONL plus a summary table.

## Metrics (manual)
- Root-cause accuracy (component and fault type), correct mitigation.
- Steps, cost per investigation, latency p50/p95.
- Outbound tokens per investigation, canary leaks.

## Acceptance criteria
- [ ] `make eval` runs unattended and is reproducible.
- [ ] `results/baseline-<date>.md` committed with the frontier-only baseline.
