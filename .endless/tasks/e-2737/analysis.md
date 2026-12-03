## Why this shape

**Reason-blind today.** Of the cwd bind's six ways of not binding, five return `nil` with nothing logged. Only E-2418's refusal speaks. The PreToolUse gate therefore guesses at the reason. In the go-doterr E-2736 incident the guess ("another live session holds the lock") was wrong: the lock named the session itself. The guess sent that session to blame its spawner. A typed outcome makes the reason a value that every caller can report and log.

**Retry at SessionStart and at the gate (Mike chose Q1-B).** An in-process retry at SessionStart cannot help when the SessionStart hook returns before the bind, which a failed `TouchSession`, `RecordActivity` or worktree adoption does. It also cannot help with a cause that outlasts its backoff. The gate already detects the exact state, unbound inside a task worktree, so trying the bind there covers both cases. The cost is that the first turn ran without the task context SessionStart injects. Mike's framing: a retry can only help, so a failure it does not fix fails no more often than now.

**The gate binds only when the task has no other holder.** E-2418 refuses a fresh start (`source == startup`) when the task's earlier holder has ended, so the work continues from that holder's transcript. A PreToolUse payload carries no source, so the gate cannot tell a fresh start from a resume. Binding past an ended holder there would undo E-2418. Refusing to bind whenever any holder exists keeps E-2418 whole. A session that loses out still gets the real reason.

**The gate reruns the bind instead of reading a stored reason (Q2-A).** Rerunning needs no new state and reports the cause as it is now. A `sessions` column would need a migration and could be stale. `user-machine.jsonl` is documented as write-only and best-effort, so reading it back would change its contract. The SessionStart reason is still in that log.

**Backoff 200/400/800 ms (Q4-A).** Each SQLite statement already waits up to 5 s for a lock (`busy_timeout`), so plain contention is already absorbed before a retry runs. A long schedule would stall a start that fails for good, and the gate now catches longer causes at the next tool call.

**Faults only for unexplained declines (Q3-A).** A declined bind with a DB error or an unreadable holder list is a defect. A fault makes it visible in triage and in E-2589's outage display, beyond one machine's log. A lock held by a live session, or E-2418's refusals, are situations with a stated reason, not defects. E-2418 already files its own present-holder fault.

**`heldElsewhere` stops failing open.** It let the bind proceed when holders could not be read, because refusing would strand the session. With retries, a stated reason and a gate that tries again, the session is no longer stranded. Binding past an unread holder list risks the very second claimant E-2418 prevents.

**Hook time limit.** Claude Code gives a command hook 60 s by default, and the Endless hooks set no `timeout`. The SessionStart hook is synchronous, so its retry delay is added directly to session start. That is why the SessionStart budget stays near 1.4 s and longer causes are left to the gate.
