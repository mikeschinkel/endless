# Post-land items

Some plan items can only be done after the land: the work needs the landed, migrated, locally installed result. Writing a row into a table the task's own migration creates is the usual case — the main database gets the migration only when the work lands and is installed. A **post-land item** is such an item that **produces no code**. It stays in the task's plan rather than becoming a follow-up task, because it needs none of a task's lifecycle: no worktree, no verify, no land.

**A post-land item produces no code.** If doing it turns out to need code, the code goes back onto the same task: with the user's approval the landed task is reopened in place, and it verifies and lands again. See **Code after the land: reopen the task** below.

---

## Marking an item

The mark goes on a `deliverable` item only — an exclusion is kept or not, never done later.

- **Planned:** `post_land = true` in an `--items-file` `[[item]]` table, or `--post-land` on `endless task plan add` and `endless task plan edit` (`--no-post-land` clears it). The mark is part of what the user approves: changing it makes the item differ from its approval until the user approves it again.
- **Unforeseen:** you reconciled an item `blocked` because it cannot be done before the land, and the reconcile filed a `blocked` question. If the user agrees it is post-land work, record their answer with `endless question answer EQ-<n> "<answer>" --by user --post-land`. That marks the item and counts as the user's approval of the mark — one act by the user, no separate approve.

## Before the land: `deferred`

Reconcile a post-land item as **`deferred`**. Only a post-land item may carry it. It is not a discrepancy: it files no question, and the gate before `unverified` passes it. The reconcile output says that the land will set `landed` and names the post-land reconcile to run then.

An item that cannot be done before the land and is not marked post-land is reconciled `blocked`, as before.

## The land: `landed`

`endless worktree land` — `--record-only` included — sets the task to **`landed`** instead of `assumed` when it has an open post-land item, and lists the open items. `--keep-status` leaves the status alone, as always.

An **open** post-land item is an active post-land item whose current verdict is missing or `deferred`, or is a discrepancy whose question is still open.

`landed` (⇣; the session-status action ⊡ post-land, ranked above ⏚ shipped):

- **still blocks its dependents** — the work is not finished;
- is **frozen** apart from its post-land items: no edits, no new items, and the reconciliation in force at the land never changes;
- is listed by `task active`, and `task show`, `task list` and the per-prompt hook context name its open post-land items;
- moves to `assumed` **by itself**, never by hand: `task assume`, `task confirm` and `task update --status assumed` are refused, and there is no route to `confirmed`;
- may be reopened (`revisit`), declined, obsoleted or superseded by the user;
- goes back to `underway`, with the user's approval, when its post-land work needs code (`endless task reopen <id> --by user`; see below).

## After the land: the post-land reconcile

Once the work is landed and installed, do the post-land items, then run `endless task reconcile <id>` on the `landed` task. It shows the post-land items with their current verdicts and a file to fill in, and `--file` records it.

- It takes entries for **post-land items only**, and refuses any other. Name any subset of them, at least one; an item you leave out keeps the verdict it has.
- Each entry is written as its own **post-land row**, keyed to the reconciliation in force at the land. Earlier reconciliations are untouched and no other item's verdict is copied. An item's current verdict — what `task plan list`, the reconcile display, the hook and the gate read — is its newest post-land row, else its entry in the reconciliation.
- `deferred` again means the work still waits.
- A discrepancy files a question, exactly as before the land, and `answer_holds` / `reask` compare against the item's previous **post-land** row. The task stays `landed` until the item settles: answer the question, then reconcile it again.
- **Refused when the branch has code since the land**: if the branch has changes outside `.endless/` (its fingerprint is not `empty`), nothing is recorded. The refusal lists the changed files and asks for the user's approval to reopen the task — see below.

The reconcile that leaves **no open post-land item** — every one has a non-`deferred` verdict and every post-land discrepancy's question is settled — moves the task to `assumed`.

## Code after the land: reopen the task

When the post-land work needs code, commit it in the task's own worktree. The post-land reconcile then refuses, records nothing, and lists the files the branch changed since the land.

1. Tell the user which files changed and why the post-land work needs them, and ask whether to reopen the task.
2. On a yes, run `endless task reopen <id> --by user`. It moves the task `landed → underway` in place: the same worktree, the same session, the same approved plan items, and the same type — a reopened bugfix is still a bugfix. `--by user` records that the user approved, and an agent's reopen is refused without it; the user may run `endless task reopen <id>` themselves. The event records the approval and the changed files.
3. Finish the code, then go round again: reconcile (open post-land items `deferred` again), `unverified`, the user's verify, and the land. The land appends a second landing; the first stays on record. If post-land items are still open, it sets `landed` again, and a post-land verdict recorded against the first land's reconciliation no longer counts — the new reconciliation is the one in force.

On a no, move the change to a follow-up plan task (`endless task add "<title>" --type plan --cleans-up <id> --brief "..." --spawn|--no-spawn`), take it off this branch, and reconcile again. A follow-up is also the route for code the post-land work does not need.

`task reopen` refuses a landed task whose branch has no code since the land: there is nothing to reopen it for. Landed work found wrong is still the user's `endless task update <id> --status revisit`. `task update --status underway` never takes `landed → underway` — only `task reopen` does, because only it checks for the code and records the approval.

## Withdrawing a post-land item

The user, and no agent, may withdraw a post-land item of a `landed` task: `endless task plan withdraw <id> P<n>`. Its open post-land questions are closed as moot, and the task moves to `assumed` if that leaves no post-land item open. An agent that thinks an item should go asks the user.
