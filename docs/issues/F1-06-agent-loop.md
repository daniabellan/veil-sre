# F1-06 · Agent loop (MANUAL ZONE)

**The human writes `src/veil/agent/loop.py`.** Agents may write tests, the frontier model adapter (`ports/` + `adapters/`) and the report model, but not the loop itself.

## Scope
- Hypothesis-driven investigation: initial context → hypotheses → probes with tools → each hypothesis validated, invalidated or inconclusive → report.
- Budgets: max steps, max tokens, max wall-clock time.
- Error recovery: malformed queries, failing tools, loops without progress.
- Frontier model only in this phase.
- Report as a Pydantic model: summary in plain language, impact, root cause, evidence, proposed mitigation, hypotheses with status.

## Acceptance criteria
- [ ] One scenario investigated end to end, producing a valid report.
- [ ] Budget and recovery paths covered by tests with a mocked model.
