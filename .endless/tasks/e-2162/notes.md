From E-2206 (2026-10-31), Mike: there is no valid reason for an agent EVER to run, ask to run, or suggest dropping an Endless-managed worktree; dropping one pulls the floor out from under the session standing in it. Two changes: (1) the refusal this task adds for worktree drop covers that; (2) the guide must say agents never suggest or ask for a worktree drop. docs/guide/orchestration.md currently says 'Do not run worktree land (or worktree drop) without asking your user first', which invites the ask; take worktree drop out of that sentence and state the never-suggest rule instead.


## Scope added by E-2698 (Mike's decision, ED-1695)

Add `endless project release` (E-2689) to the user-only commands this task refuses when an agent is the actor. Publishing commands are human-only first; letting an agent run them under prior approval is a later, separate task.
