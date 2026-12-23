# Workflow: agents in Orca

How work in this repo is split between the human and coding agents. Every agent reads this before starting.
Orca runs each agent in its own Git worktree; the human sees them all in one sidebar.

## Core rule
**One issue → one worktree → one branch → one agent session → one PR.**
A new goal gets a new session. Agents share no memory: anything another agent or a later session needs is
written down (see "Where information lives").

## Roles
| Role | Does | Does not |
|---|---|---|
| **Human** | Picks issues, takes design decisions, approves every publication to GitHub, merges | Hand off a decision silently |
| **Coordinator** | Starts workers, collects their reports, summarises them for the human | Write product code, or steer a task whose agent is open |
| **Author** | Implements one issue in its worktree, with tests; local commits | Review its own work; publish without approval |
| **Reviewer** | Reviews a PR in a fresh session and reports findings | Edit files or write to GitHub |
| **Planner** | Proposes a design and the decisions it needs, then waits | Write code before the human approves the plan |

A session may switch roles between tasks, but never reviews code it wrote.

## Worktree tree
```
main                        never worked in directly
├── <issue>-<slug>          sibling: independent work
│   └── <issue>-<slug>      child: needs its parent's unmerged code
└── <issue>-<slug>          sibling
```
- **Siblings** branch from `main` and do not depend on each other.
- **A child** branches from its parent's branch. When the parent changes, the child rebases onto it; when the
  parent merges, the child rebases onto `main`.
- Name worktrees and branches after the issue (`5-mcp-tools`, `feat/5-mcp-base`). Branch names are public:
  they describe the technical change only.
- Remove a worktree once its PR is merged.

## Lifecycle of an issue
```
1. Plan       planner proposes → human decides → decisions written into the issue
2. Build      author implements, tests, commits locally
3. Review     reviewer in a fresh session → findings to the coordinator or the human
4. Fix        human chooses which findings to fix → author fixes
5. Understand human reads the key changes and can explain the why
6. Publish    human approves push and PR → CI → human merges
7. Close      decisions recorded, worktree removed, children rebase onto main
```

## Where to give instructions
| Want | Write it |
|---|---|
| A decision or change in one task | In that task's agent chat |
| Fan-out work, status of all tasks, summaries | In the coordinator's chat |
| Something every agent must know | In a file: `CLAUDE.md`, this file, the issue |

Do not give the same instruction to two agents. Messages relayed through the coordinator lose detail; prefer
talking to the agent that does the work.

## Where information lives
| What | Where |
|---|---|
| Permanent rules | `CLAUDE.md`, this file |
| What to build and acceptance criteria | GitHub issue |
| Why it was built this way | PR description, or an ADR in `docs/` for decisions that outlive one PR |
| Where an unfinished session stopped | Handoff note kept outside the repo |
| In a chat only | Nothing that must survive the session |

## Context hygiene
- Start a new session when the goal changes, or when the agent repeats questions or forgets decisions.
  Write a handoff first if work is unfinished.
- Long searches and reads go to an ephemeral subagent: only the conclusion comes back.
- At most two agents write code at the same time. The limit is what the human can review.

## Orca mechanics
- Start a sibling: `orca worktree create --name <name> --issue <n> --agent claude --prompt "<brief>"`.
- Start a child: add `--parent-worktree <selector> --base-branch <parent-branch>`.
- Delegate work that must report back (reviews, investigations): `orca orchestration worker-start` from the
  coordinator. Orca wakes the coordinator with the result; do not poll.
- Message a running agent: `orca orchestration send`, or type in its chat.
- See everything: `orca worktree ps`.

## Agent defaults
- Model: Opus 5.5 (`claude-opus-5-5`, pinned) with medium effort, set in `.claude/settings.json`. Launch flags
  (`--model`, `--effort`) override it for one session: do not pass them unless the human asks.
- Permission mode: auto. Claude Code ignores `auto` in project settings, so each machine sets it in the user's
  `~/.claude/settings.json` (`"permissions": {"defaultMode": "auto"}`). The project file disables bypass mode.
  Do not switch to manual or bypass mode.
- Deny rules in `.claude/settings.json` apply to every agent. A denied action is reported to the human, never
  worked around through another agent, script or tool.

## Publishing
See "Publishing to GitHub" in `CLAUDE.md`: nothing reaches GitHub without the human's explicit approval.
