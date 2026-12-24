# Veil — private-by-default AI SRE agent

Veil investigates infrastructure incidents in Kubernetes and explains them in plain language.
A local model (privacy gate) pseudonymizes and compresses all telemetry before any call to a
frontier model. Fixes are proposed as pull requests to the GitOps repo, never applied directly.

The full plan lives outside this repo. What matters here: evaluation first, read-only agent,
human in the loop, measurable privacy (canary leaks must be 0).

## Language
- Everything in this repo is written in English: code, comments, docs, commit messages, PRs and issues.
- Always reply to the user in the language they write in.

## Environment
- Development: WSL2 distro `veil` on the RTX 4090 PC. Kubernetes with kind (context `kind-veil`).
- vLLM runs outside the cluster during development. The T1 model must fit in 10 GB
  (`--gpu-memory-utilization 0.4`, same max context as the RTX 3080 server).
- The home server is the future deployment target. Do not connect to it.

## Commands
- `make setup` — install dependencies with uv and pre-commit hooks
- `make check` — ruff, mypy --strict, pytest (run before every PR)
- `make cluster-up` / `make cluster-down` — reproducible kind cluster with the observability stack
- `make eval` — run the evaluation harness and write results to `results/`

## Manual zones (the human decides the design)
Agents write all code, these paths included. What the human owns here is the design: the
rules, thresholds, definitions and schemas, and the reasons behind them.
- Before creating or modifying a file under these paths, present the design decisions and get
  the human's explicit approval in the current session. Without it, write only tests.
- Bring each decision with its options and let the human reason about it before giving your
  recommendation and its trade-offs: the human must be able to defend every choice.
- Record the decisions and their reasons in the PR description, or in an ADR in `docs/` when
  they outlive one PR. A later change that alters an approved decision needs approval again.

Paths:
- `src/veil/agent/loop.py` — the agent loop
- `src/veil/router/` — routing policy
- `src/veil/gate/detectors/` — deterministic secret and PII detectors
- `src/veil/eval/metrics/` — evaluation metrics

## Hard rules
- Agent tools are read-only. Never implement a tool that reads Kubernetes Secrets.
- Only use the kube context `kind-veil`. Never run apply/delete/patch against any other context.
- Never expose the fault injector, flagd or feature-flag span attributes to agent tools
  (anti-cheating). Never change scenarios or oracles in the same PR as the system under test.
- Never read `.env*` files or print API keys. Tests must not call real model providers: mock them.
- Synthetic data only. No references to any employer, past or present.
- Do not add agent frameworks (LangChain, LangGraph, PydanticAI…) to the agent loop.

## Code style
- Python 3.12, uv, hexagonal architecture: `domain/`, `ports/`, `adapters/`, plus `agent/`, `gate/`, `router/`, `eval/`.
- Strict typing (mypy --strict). Pydantic v2 contracts at every boundary (tool I/O, model I/O, eval records).
- Tests: unit for domain and gate, integration against kind, e2e via `make eval`.
- Every model call is traced with OpenTelemetry (GenAI semantic conventions) and records tokens, cost and route.

## Workflow
Work runs as several agents in Orca, each in its own worktree, with parent and child worktrees for dependent
work. Roles, worktree tree, lifecycle and where instructions and decisions go: @docs/WORKFLOW.md
- One GitHub issue → one worktree/branch → one PR. Never push to `main`.
- Conventional Commits. Keep PRs small. Explain trade-offs in the PR description.
- If a task touches a manual zone or a hard rule, stop and ask.

## Publishing to GitHub (always ask first)
- Never send anything to GitHub without the human's explicit approval in the current session. This covers
  pushes (any branch), PRs, issues, comments, reviews, merges, releases and repo settings.
- Before asking, show exactly what would be published: branch name, commits, changed files, and the full
  title and text of the PR, issue or comment.
- Each approval covers only what was shown. Ask again for every later push or edit.
- Branch names, commit messages and PR text are public: describe only the technical change.
- Local commits do not need approval.
