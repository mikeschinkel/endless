## Approach

The cwd bind becomes one function that returns a typed outcome instead of `nil`, and two callers use it: SessionStart (with retries) and the PreToolUse unbound-worktree gate (one more attempt before it blocks).

### One bind attempt, with a named outcome

`autoBindFromCwd` in `internal/hookcmd/claude.go` is split. The part that decides and binds, `attemptCwdBind`, returns a `cwdBindOutcome` holding one of:

- `bound` — the bind succeeded, or the session already held this task.
- `not-a-task-worktree` — cwd names no task. Not a decline; nothing to bind.
- `bound-elsewhere` — the session already holds a different task (E-1856). Final; not retried.
- `held-elsewhere` — E-2418's refusal, carrying the existing `cwdBindRefusal`. Final; not retried.
- `lock-held-by-live-other` — another live session holds the worktree lock. Carries the lock's Claude session id, PID and tmux pane, plus that session's ES id from its `sessions` row when one exists. Retried.
- `project-path-failed`, `holders-read-failed`, `bind-write-failed` — each carries the underlying error text. Retried.

`heldElsewhere` stops failing open when it cannot read holders. It returns `holders-read-failed`. If retries cannot clear it, the outcome is reported, not bound past. That changes E-2418's fail-open, and the plan item says so explicitly.

### SessionStart: retry with a short bounded backoff

`maybeCwdBind` runs `attemptCwdBind`. For a retryable outcome it waits and tries again with exponential backoff: 250 ms, doubling each time, each wait capped at 4 s (250 ms, 500 ms, 1 s, 2 s, 4 s, 4 s, …). It stops once 15 s of wall-clock time has passed since the first attempt. That clock includes time spent inside attempts, such as a statement waiting on `busy_timeout`, and no wait is started that would end past the 15 s deadline. A final outcome (`bound`, `not-a-task-worktree`, `bound-elsewhere`, `held-elsewhere`) stops the loop at once. When retries run out on a retryable outcome:

- The session is told why, through additionalContext for the agent and systemMessage for the user, as `writeCwdBindRefusal` already does. The text names the reason, and names the holding session (ES id, tmux pane, PID) when the lock is the reason. It tells the agent that the next tool call will try the bind again, and how to bind by hand.
- `releaseOwnWorktreeLock` is NOT called. The session stays in its worktree and the gate may still bind it.

### PreToolUse: one more attempt before blocking

`unboundWorktreeDecision` keeps its existing screens: subagents, background agents, non-worktree cwd, a session that already holds a task. After them, before it blocks, it runs `attemptCwdBind` once with no backoff. The gate binds only when the task has no other holder at all, live or ended. E-2418's ended-holder rule needs SessionStart's `startup` source, and the gate cannot tell a fresh start from a resume, so any other holder makes the gate stop and report instead of binding.

- `bound`: the tool call proceeds, and a `cwd-bind` session line is logged with caller `hookcmd.unboundWorktreeDecision`.
- Anything else: the gate blocks as it does today. `unboundWorktreeInstruction` reports the reason this attempt returned in place of the "most often … lock" guess. A lock holder is named with ES id, pane and PID; a task holder with the ES id and pane from `OtherTaskHolders`.

This also covers a SessionStart that returned before reaching the bind, such as a failed `TouchSession` or a failed worktree adoption.

### Logging every decline

`internal/monitor/usermachinelog.go` gains a `bind-declined` line kind with the session id, task id, reason, attempt number, the caller (SessionStart or gate), the error text when there is one, and the holder's session id and pane when there is one. Every attempt that does not bind writes one, retries included, so a failure can be read back afterwards. It stays best-effort and write-only, like the log's other lines.

### Faults for unexplained declines

When SessionStart exhausts its retries on `project-path-failed`, `holders-read-failed` or `bind-write-failed`, it records a fault. It uses the same mechanism and fingerprinting style as `recordTaskHeldElsewhere`, under a new fault code for a declined cwd bind. `lock-held-by-live-other`, `bound-elsewhere` and `held-elsewhere` record no fault. The gate's attempt records no fault of its own, because SessionStart already filed one for that session.

### Tests

Unit tests in `internal/hookcmd` use seams for the bind write, holder read and sleep. They cover: the retry count and schedule; immediate stop on each final outcome; recovery on a retry; the exhausted-retry message naming the holder; the gate binding on retry; the gate refusing to bind when any other holder exists; the gate's message for each reason; the log line written per declined attempt; and the fault recorded only for the three unexplained reasons.
