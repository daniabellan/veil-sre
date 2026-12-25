# Agent loop

How Veil investigates an incident (F1-06): a hand-written loop, no agent framework, that drives
one model through hypotheses and read-only tools and ends with a structured report. The design
decisions below were taken by the human; this file records them and their reasons.

## Shape

```
domain/report.py            Report, Hypothesis, Evidence: the report contract
domain/investigation.py     Budget, ledger, step records, run outcome and stop reason
ports/model_client.py       ModelClient: provider-neutral request → turn + usage
adapters/anthropic_model.py the Anthropic implementation
ports/tool_gateway.py       ToolGateway: list and call tools
adapters/mcp_gateway.py     starts veil-mcp over stdio and calls its tools
agent/notebook.py           local tools: update_hypotheses, submit_report
agent/loop.py               the loop (manual zone)
config/agent.yaml           model, effort and budgets
config/model-prices.yaml    versioned price table, shared with tracing (F1-07)
```

`ModelClient` is the only way out to a model provider. The privacy gate (F2), the canary leak
detector (F1-08) and the model-call spans (F1-07) attach there, without touching the loop.

## Decisions

| # | Decision | Reason |
|---|---|---|
| 1 | Model `claude-haiku-5-5`, effort `medium`. Model and effort are run configuration, not code. Only an Anthropic adapter for now; the port is provider-neutral. | Realistic production cost first: frontier capability is likely more than the task needs, and quality is to be won later by splitting work into smaller calls (F2–F3). A run with a more capable model, to separate design failures from model failures, is optional and decided in F1-08. |
| 2 | A **step** is one model call. Budgets per investigation: 25 steps plus 1 reserved for the report; 100k input tokens per call; $0.25; 10 minutes; `max_tokens` 16k per response. The first limit reached ends the investigation. | 100k is where Haiku 5.5's price rises 5×. $0.25 leaves headroom over an estimated $0.15 (25 steps × ~50k input). 10 min covers 25 × (~5 s model + up to 10 s tools). All are estimates, to recalibrate with the first runs. |
| 2 | The cost cap is checked **before** each call against its worst case (estimated input + `max_tokens` at output price), with the report call reserved from the start. A stop asks the model for a report with what it has; the report is marked `partial`. | No step can overshoot the cap, and every run produces a report. |
| 2 | The model sees its remaining budget and spend at the end of every turn. Spend comes from one ledger, built from each response's reported usage and the price table; the same numbers go to the model-call spans. | The model and the human in MLflow see the same figures. The text goes after the tool results, not in the system prompt, so the prompt cache survives. |
| 3 | Hypothesis states: `open` → `validated` / `invalidated` / `inconclusive`. A closed hypothesis may reopen only citing a call made after it closed. Unfinished hypotheses stay `open` in a partial report. | Shows where the investigation stands; "tested and undecided" differs from "never tested". |
| 3 | Leaving `open` requires citing at least one tool call (`t1`, `t2`…) that exists and did not fail (`not_found` counts as evidence) plus one sentence on what it shows. Every transition is stored as an event. | A checkable trail, and a dataset to find false-positive transitions later. The loop checks that the citation exists, not that it proves the claim. |
| 3 | Hypotheses are managed through a structured local tool, `update_hypotheses`. At most 5 open at once and 10 in total. | Schema-validated and gradable, unlike parsed free text. The tool only edits the loop's in-memory notebook, never the cluster, and is not served by veil-mcp. |
| 4 | The model may call `submit_report` at any time. | Simple; early closure stays visible in the hypothesis states and is measured. |
| 4 | A reply with no tool call gets one nudge ("use a tool or `submit_report`"); a second in a row ends with a partial report. | Reasoning models sometimes think aloud and forget the call; ending on the first one would waste the investigation. |
| 4 | Progress = a hypothesis changed, or a new call (not identical in name and arguments to an earlier one) returned data. 3 steps without progress → warning; 5 → partial report. The count resets on progress. | Each signal alone fails: new calls alone count a string of malformed queries, data alone counts repeating one query. |
| 5 | `backend_error`: the loop retries once after ~2 s, then the model gets the error. `timeout`: straight to the model. | A transient blip should not cost a model step; a timeout usually means the query is too broad. Retries appear in the trace. |
| 5 | `invalid_input`: the backend's message goes to the model. After 3 failures in a row on one tool, a fixed syntax reminder for that tool is added. The tool is never disabled. | Losing a tool would cripple the investigation; the no-progress rule ends hopeless loops. |
| 5 | `unauthenticated`, veil-mcp dying, or a provider error left after the SDK's retries: abort, outcome `failed`. `forbidden` goes to the model. | Infrastructure failures are excluded from accuracy instead of counted as agent failures. The tools also answer `forbidden` for namespaces the agent may not read, which is the model's mistake. |
| 5 | `truncated` results get a hint ("50 of 340 shown: narrow the query"). A result over ~10k estimated tokens (characters / 3, see below) is replaced by an error asking for a smaller `max_*` or `lookback`. | At the current maxima a single result can exceed 25k tokens. Cut JSON misleads more than it helps. |
| 6 | The loop reaches tools through a `ToolGateway` port: an MCP client of veil-mcp for runs, an in-memory fake for tests. Local notebook tools are merged into the same list. | The identity check and the flagd filter stay in veil-mcp only; tool schemas have one source; tools can be deployed apart in F5. The loop becomes async, and parallel tool calls run concurrently. |
| 7 | Outcome `completed` / `partial` / `failed`, stop reason, spend against budget. | Needed by the eval (F1-08) and by the reader. |
| 7 | Root cause: component (a Kubernetes name, same pattern as the oracle), fault type from Veil's own list in `domain/` with the oracle's values plus `other`, and a free-text explanation. Present only if it points to a `validated` hypothesis. | Exact grading without making `domain/` import from `eval/`. No validated hypothesis → no root cause, rather than an invented one. |
| 7 | Mitigation: action + target + rationale, plus a plain explanation. Never applied; in F5 it becomes a pull request. | Gradable and ready to turn into a PR. |
| 7 | Evidence is cited by call id and claim only. Raw data stays in the trace. | Reports go to `results/`, and the baseline is committed: excerpts could carry canaries or user data into a public file. |
| 7 | Confidence 0–1 on the root cause. Impact: affected services, user-facing or not, estimated start, plus free text. | Allows measuring calibration and time to detection. |

## Contract details

How the contracts in `domain/` apply the decisions above:

- **Worst case of a call:** every prompt token at the dearest prompt rate (a cache write costs
  1.25× plain input), plus the full `max_tokens` at the output rate.
- **The report call's reserve** assumes its prompt is the next call's prompt plus that call's
  `max_tokens` plus `report_headroom_tokens` (20k) for the tool results in between. The loop
  checks again once a turn's results are known, at their real size.
- **The report call is exempt from the 100k prompt limit:** it must happen even when the
  context limit is what stopped the run. Its cost is still covered by the reserve.
- **Token estimate:** characters / 3, which leans high for dense JSON. It is used only for text
  the provider has not counted yet; everything else uses the provider's reported usage.
- **Mitigation target:** `deployment/`, `pod/`, `service/` or `node/` plus a Kubernetes name. No
  namespace: the agent only reads `shop`.
- **A report is checked whole:** every hypothesis has its full history of events, each change
  cites evidence, the last event matches its status, and a closed hypothesis has evidence.

## Open questions, to revisit with the first real runs

These were decided by default, without data. Revisit them once runs exist (not before midday
2026-12-26, when old flagd data has left the stores):

- Is Haiku 5.5 capable enough, and how far is it from a stronger model on the same loop?
- The budget figures are estimates.
- Does a closed fault-type list bias the model toward its values?
- Is the model's self-reported confidence calibrated at all?
- The evidence check is only syntactic: how often does a cited call not support the claim?
- Do 5 open / 10 total hypotheses push the model to close hypotheses as `inconclusive` early?
- Does "submit any time" lead to premature reports?
- How often does the 10k-token result cap waste a call?
- Are reports readable without raw excerpts, or does the reader always need the trace?
- Does the no-progress rule let aimless but valid exploration run to the step cap?

## Pull requests

In order, each from `main` after the previous one merges:

1. Contracts: `domain/report.py`, `domain/investigation.py` (budget, ledger, outcomes), this file.
2. Model port and Anthropic adapter, price table and agent config, fake model for tests.
3. Tool gateway: port, MCP adapter, notebook tools, fake gateway.
4. The loop and a command to run one investigation; tests of every budget and recovery path
   with a mocked model. The live end-to-end run happens after midday 2026-12-26.
