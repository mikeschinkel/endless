# E-2799 synthesis: making it cheap to get a task back to settled

## The problem
A landed task can be pulled back to "unsettled" when its branch gains a commit after the land. Getting back to settled meant the whole lifecycle: revisit, underway, reconcile, unverified, verify, land. That happened even when the commit was Endless's own file, or was already on main under another hash. A related loop shows up on every rough land. Verify passes, land fails, the agent commits a fix, the reconciliation goes stale, verify refuses, and Mike has to ask the agent to reconcile again. The re-reconcile almost always says "verdicts unchanged."

These are three separate problems:
1. **Misplaced Endless commits.** E-2684 owns that (auto-commits go to the default branch). E-2798 traces Endless commits back to whatever made them. Many other ways a branch moves after a land have no "don't do that" fix, so streamlining is still needed.
2. **A misleading unsettled signal.** It counts commits by hash, so a commit whose patch is already on main still reads as unlanded, including in session monitor.
3. **No cheap way back to settled.**

## Positions Mike took
- **Settled is a claim about the branch, not the task.** We can't know why a commit appeared; it could be the user's own work that belongs in the task. "Unsettled" is Mike's signal that work remains before he closes a session. (Recorded as a decision.)
- **No process theater.** Routing a small post-land change to a new task, or through the full cycle, costs more than it saves. The fix makes the small change cheap to land on the task it belongs to.
- **Exempting Endless's own commits by trailer or path is too fragile.** It's a last resort. Commit provenance (E-2798) stays a diagnostic and doesn't become something the gates trust.
- **Reconciliation is extremely valuable.** Almost all of its value is in the first reconciliation, which surfaces drift from the plan before verify. Its two costs are the rubber-stamp re-reconcile after fix-ups, and asking Mike to approve again something he already approved in conversation.

## Recommended approach
**Gate the delta, not the task.** When a settled task's branch moves, the only question is what changed between the last verified commit and the branch tip. Land sorts that delta into three cases:
- **Patch already on main:** land rebases (rebase drops patch-equivalent commits, as many as there are), the branch equals main, and the task is settled. Mike does nothing. Unsettled detection and session monitor use a patch-equivalence check (`git cherry` style), so they stop reporting work that isn't there. Monitor stays read-only; the cleanup happens in land.
- **Only Endless-managed files** (the set land already auto-commits): land lands them with no gate.
- **Code:** land shows the delta. A small one is shown inline. Over about half a screen, land points to a review command with `-p` paging and colour, then a separate accept run. The accept names the reviewed commit (land prints the exact `--accept-delta <sha>` command), so if the branch moved since the review, the accept is refused. Mike's accept stands in for verify, is recorded as an event, and the task stays settled. **This is a trial:** the risk is accepting agent code that wasn't read. The decision to keep it waits for the trial.

**Fix-up commits after reconciliation:**
- Add `endless task reconcile <id> --carry "<what the commit fixed>"`, where the agent asserts the prior verdicts still hold. The relaxation depends on a condition, not a status: no plan item changed since the reconciliation, and the agent carried the verdicts. It covers a failed land and a small failed verify alike. This loses no real safety: a rubber-stamp re-reconcile, by the same agent, catches nothing a carry misses, and the user still re-verifies the new code.
- A PostToolUse hook on `git commit` in a task worktree, when the commit makes the reconciliation stale, adds context to the agent's turn (not a prompt to the user). It says to run a full reconcile if the commit changes what any plan item delivers, and `--carry` otherwise. That makes sure the agent decides at commit time instead of the user discovering it at verify.

**Verify checks that the land would merge cleanly** with `git merge-tree --write-tree`, which is read-only, so there's nothing to revert. That catches the most common "verify passed, land failed" cause before verify. This is folded into E-2222, which adds the same pre-flight on the agent side as `land --check`.

**Approval given in conversation is recorded when it's given.** A grown item Mike approves mid-work is added already approved, with his words quoted, so reconciliation files no `more` question and doesn't ask again.

## What changes where
- **Lifecycle:** a user-owned land on a settled (assumed/confirmed) task, where the delta acceptance stands in for verify. The task stays settled without reopening. Empty and Endless-only deltas settle with no user step.
- **Reconciliation gate:** being current also holds when the reconciliation was carried and no item changed. Grown items approved in conversation need no question.
- **worktree land:** delta sorting, a patch-aware rebase, a review command or inline diff, and `--accept-delta <sha>`.
- **task verify:** a read-only merge check against main.

## What still needs the full cycle
A deliberate reopen, chosen by a person, for work that is wrong. Also any change to a plan item, which needs a real reconcile.

## Deferred ideas (noted on the owning tasks)
- An independent `claude -p` judge that reads the delta against the plan items instead of trusting the agent's carry. It's independent of the agent, but slow, non-deterministic, and it would make the Claude CLI a dependency of reconcile for other users. Try it only if carries prove wrong. Noted in E-2802's analysis.
- An actual rebase in verify, so what's verified is exactly what lands. Try it only if the read-only merge check proves insufficient, and make it easy to revert. Noted in E-2222's analysis.

## Aside
E-2222 couldn't be spawned because its plan had no items. It now has items P1–P10, drawn from its existing plan plus the verify check folded in from this brainstorm. They are waiting for Mike's approval.

## Follow-ups
Filed, then consolidated under ED-1550 into three new tasks plus a fold into an existing one:
- E-2801 Sort a settled task's branch delta at land
- E-2802 Let fix-up commits carry reconciliation verdicts (with the commit-time hook; the claude -p judge is noted in its analysis)
- E-2804 Record grown items approved in conversation
- E-2222 (existing) Add a land --check pre-flight for agents. It gained P10 (verify runs the same pre-flight) and an analysis note on rebasing in verify. It supersedes E-2803 and E-2806; E-2802 supersedes E-2805.
- Decision ED-1704: a task is settled only while its branch holds no patch that main lacks. A second decision, that the user's accept at land stands in for verify on a settled task, waits until the E-2801 trial shows whether it holds.
