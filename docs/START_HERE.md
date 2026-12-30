# Start here

Map of this repo's working docs. Open this first in Orca.

| File | What it is |
|---|---|
| `CLAUDE.md` | Rules every coding agent follows: manual zones, hard rules, workflow. Claude Code reads it automatically in every worktree. |
| `docs/WORKFLOW.md` | How agents work in Orca: roles, parent and child worktrees, issue lifecycle, where instructions go. |
| `.claude/settings.json` | Agent defaults (model, effort, auto permission mode) and permission rules (deny reading `.env`, Windows drives, kubeconfig, the agent token; ask before destructive commands). |
| `docs/SETUP.md` | One-time setup of the development machine (WSL distro, tools, GitHub, Orca). |
| `docs/ROADMAP.md` | Phases F1–F5 and what each one delivers. |
| `docs/issues/F1-*.md` | Text of the Phase 1 issues, with acceptance criteria. |
| `scripts/create_f1_issues.sh` | Creates those issues on GitHub (`gh` must be authenticated). |

## Daily loop in Orca
1. Pick an issue in Orca's GitHub panel → open a worktree from it (a child worktree if it needs unmerged work).
2. Issues labelled `manual-zone` need the human's approval of the design before agents write code there (see `CLAUDE.md`).
3. Max 2 agents writing code in parallel. A fresh agent reviews each PR; run `make check`.
4. The human approves every push and PR, then merges. Remove the worktree after the merge.

Full workflow: [WORKFLOW.md](WORKFLOW.md).
