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
3. Review     reviewer worker in a fresh session → findings to the coordinator → summary to the human
4. Fix        human chooses which findings to fix → author fixes
5. Understand human reads the key changes and can explain the why
6. Publish    human approves push and PR → CI → human merges
7. Close      coordinator removes the worktree, re-parents and rebases children, updates handoffs
```
Nothing starts on its own: every step has an owner who starts it (see "Running each step in Orca").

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

## Running each step in Orca
`<branch>` is the issue's branch, `<brief>` follows the template below. Commands are for Orca 1.4; check
`orca <command> --help` when Orca is updated.

| Step | Started by | Command | What comes back |
|---|---|---|---|
| 1. Plan | Coordinator, when the human picks an issue | Sibling: `orca worktree create --name <issue>-<slug> --no-parent --issue <n> --agent claude --prompt "<brief>"`. Child: replace `--no-parent` with `--parent-worktree branch:<parent-branch> --base-branch <parent-branch>` | Proposal and open decisions in the agent's chat; the human writes the decisions into the issue |
| 2. Build | Human, by approving the plan in that chat | None: the same session becomes the author | "Ready for review" in its chat, with commits and `make check` output |
| 3. Review | Coordinator, never the author | `orca orchestration worker-start --environment local --worktree branch:<branch> --agent claude --spec-file <brief-file>` | Findings in the worker's `worker_done`; Orca wakes the coordinator, who summarises them for the human |
| 4. Fix | Human picks findings in the author's chat. If no author session is open, the coordinator starts one | Worktree exists: `orca agent launch --agent claude --worktree branch:<branch> --prompt "<brief>"`. Worktree gone: `orca worktree create --name <issue>-<slug> --no-parent --base-branch origin/<branch> --issue <n> --agent claude --prompt "<brief>"`, and the brief starts with `git switch <branch>` | Fix commits and `make check` output in the author's chat |
| 5. Understand | Human | None | The human can explain the why |
| 6. Publish | Author, after the human approves what it showed | `git push`, `gh pr create` | PR link and CI result in the author's chat |
| 7. Close | Coordinator, after the human merges | See "Close-out" | Short report to the human |

- The review brief is the issue, the branch and its base; for a fix session it is the chosen findings. The
  reviewer's spec says to report with `worker_done` and to edit nothing.
- Messages to a running agent: `orca orchestration send --to <handle> --subject "<topic>" --body-file <file>`,
  or type in its chat. Handles come from `orca worktree ps`. Orca wakes the coordinator; do not poll.
- See everything: `orca worktree ps`.

### Brief template
Every author, reviewer and fix brief has these lines; write "none" rather than drop one.
```
Role and issue: <author|reviewer> of #<n> (<title>). Read CLAUDE.md, docs/WORKFLOW.md, the issue and its comments.
Branch: <branch>, based on <main|parent-branch>. Parent worktree: <selector|none>.
Work: <what to do; for a fix, the findings the human chose>.
Do not touch: <files or areas, manual zones included>.
Checks: make check <and any other command>.
Report: <what> to <the human in this chat | the coordinator with worker_done>.
Nothing is published to GitHub without the human's approval: show it and wait.
```

### Close-out
Owned by the coordinator, after the human merges a PR:
1. Remove the worktree: `orca worktree rm --worktree branch:<branch>` (the local branch is kept; add
   `--delete-branch` to delete it once Orca proves it merged). The remote branch is deleted by GitHub on
   merge (repository setting *Automatically delete head branches*). Delete any branch left over only after
   checking that its PR is merged and it has no commits missing from `main`.
2. For each child: `orca worktree set --worktree <child> --no-parent`, then tell its agent to rebase onto
   `main` (`orca orchestration send`). With no agent open, start one with `orca agent launch`.
3. Update the handoff notes that named the removed worktree or branch, and say where follow-up work for the
   merged PR now lives.
4. Report to the human what was removed, rebased and still open.

## Agent defaults
- Model: Opus 5.5 (`claude-opus-5-5`, pinned) with medium effort, set in `.claude/settings.json`. Launch flags
  (`--model`, `--effort`) override it for one session: do not pass them unless the human asks.
- Permission mode: auto. Claude Code ignores `auto` in project settings, so each machine sets it in the user's
  `~/.claude/settings.json` (`"permissions": {"defaultMode": "auto"}`). The project file disables bypass mode.
  Do not switch to manual or bypass mode.
- Deny rules in `.claude/settings.json` apply to every agent. A denied action is reported to the human, never
  worked around through another agent, script or tool.
- Orca skills: each machine installs Orca's bundled skills, as it sets the permission mode, and reinstalls them
  after updating Orca so they match its CLI: `orca skills install --skill orca-cli --skill orchestration`.
  Agents use `orchestration` to start workers and get results back, and `orca-cli` for worktrees, agent
  launches and handoffs.

## Precedence between skill sets
When rules or skills disagree, the first in this order wins:
1. `CLAUDE.md`, then this file.
2. Orca's skills (`orca-cli`, `orchestration`) for worktrees, workers, messages and handoffs.
3. Other skills, such as the superpowers plugin, only where they do not conflict with 1 and 2.

Known conflicts with superpowers:
| Skill | Use instead |
|---|---|
| `using-git-worktrees` | `orca worktree create`, so the worktree shows in Orca |
| `subagent-driven-development`, `dispatching-parallel-agents` | Orca workers for reviews and parallel code work; subagents only for searches and reads |
| `finishing-a-development-branch` | Steps 6 and 7 above: nothing is merged or published without the human |
| `using-superpowers` | Its "a skill before every response" rule does not apply; load a skill when the task needs it |

Skills that do not conflict, such as `test-driven-development`, `systematic-debugging` and
`verification-before-completion`, apply as usual.

## Publishing
See "Publishing to GitHub" in `CLAUDE.md`: nothing reaches GitHub without the human's explicit approval.
