# Start here

Map of this repo's working docs. Open this first in Orca.

| File | What it is |
|---|---|
| `CLAUDE.md` | Rules every coding agent follows: manual zones, hard rules, workflow. Claude Code reads it automatically in every worktree. |
| `.claude/settings.json` | Permission rules for Claude Code (deny reading `.env`, Windows drives, kubeconfig; ask before destructive commands). |
| `docs/SETUP.md` | One-time setup of the development machine (WSL distro, tools, GitHub, Orca). |
| `docs/ROADMAP.md` | Phases F1–F5 and what each one delivers. |
| `docs/issues/F1-*.md` | Text of the Phase 1 issues, with acceptance criteria. |
| `scripts/create_f1_issues.sh` | Creates those issues on GitHub (`gh` must be authenticated). |

## Daily loop in Orca
1. Pick an issue in Orca's GitHub panel → open a worktree from it.
2. Issues labelled `manual-zone` are written by the human. Agents may only write tests and adapters around them.
3. Max 2 agents in parallel. Review the diff in Orca, run `make check`, open the PR.
4. End of session: one commit and one line in the project log.
