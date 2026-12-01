# Reopen a landed task in place for code its post-land work needs

## Approach

When a post-land reconcile (`endless task reconcile E-n` on a `landed` task) finds changes outside `.endless/` on the branch since the land, it still records nothing. But its refusal no longer sends the agent to a follow-up task. Instead it:

1. explains the problem: the task is landed, the branch has code since the land, and a post-land reconcile records no code;
2. lists the files changed since the land, so the agent can tell the user what happened;
3. names the reopen and tells the agent to ask the user to approve it in the chat before running it.

Once the user approves, the agent runs `endless task reopen E-n --by user`. On a `landed` task whose branch has code since the land, `task reopen` moves the task `landed → underway` in place. It keeps the same worktree, the same session binding and the same approved plan, and records the files that prompted the reopen. Run by an agent, it is refused without `--by user`, because the flag records the user's approval, as `question answer --by user --post-land` already does. The user can run it in their own pane without the flag. On a `landed` task with no code since the land, `task reopen` is refused: there is nothing to reopen for, and the existing user-only `landed → revisit` route still covers "the landed work is wrong".

The transition table gains one edge, `landed → underway`, actor user, for implementation types (`todo` and `bugfix`). The lifecycle diagram and its embedded copies are regenerated with `just lifecycle-index`.

From `underway` the task follows the normal route: reconcile, `unverified`, the user's own verify, then land again. The land appends a second `task_landings` row. The pre-land reconcile marks still-open post-land items `deferred` again, and the second land sets `landed` again if any are still open. Post-land verdict rows are keyed to the reconciliation that was in force at the first land, so the new reconciliation supersedes them. A test pins that an item's current verdict comes from the newest reconciliation's land, not a stale post-land row.

The task keeps its own type: a reopened `bugfix` stays a `bugfix` and a `todo` stays a `todo`. Its earlier land, its post-land rows and its status history stay in the ledger unchanged.

Docs: `docs/guide/tasks/post-land.md` replaces "Code means a follow-up task" with the reopen flow, and its reconcile bullet "Refused when the branch has code since the land" now describes the refusal and the approved reopen. The `landed` row of the status table, the `task reopen` help text and the guide cross-reference are updated to match. A follow-up plan task (`--cleans-up`) remains the route for a finding the post-land work does not need.

## Analysis

Mike called the follow-up route process theater. The task has just landed, its own session holds the change in its retained worktree, and a task can already land more than once (`task_landings` is append-only). A follow-up can also have post-land items that need code of their own, which needs yet another follow-up with no end. Since E-2711 that follow-up must even be a plan task with its own planning session.

Who reopens (Mike, in planning): the reconcile refusal explains the problem and lists the changed files. The agent asks the user, and on a yes runs the reopen. This keeps the reopen visible, unlike a silent reopen done by the reconcile, while the user's approval costs one "yes" in the chat rather than a separate command in another pane. `--by user` follows the existing precedent for an agent recording an act the user approved.

Why `underway` and not `revisit`: `revisit` means the plan needs re-evaluation. Here the plan holds and only code is added. A direct edge also keeps the session's claim, so no re-claim step is needed.

Why any code reopens: Endless cannot tell code the post-land work needs from other code, since the fingerprint only says the branch has changes. Asking the user is what separates the two: if the user says no, the agent moves the change to a follow-up instead.
