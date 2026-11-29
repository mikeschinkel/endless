# Claude Code session forking for Endless task planning

Nov 29, 2026 · @Mike Schinkel

## Purpose and framing

This is exploratory research for a Claude Code session to review. It is not a list of approved changes. The goal is to check whether Endless's session-tracking hooks correctly handle `SessionStart` with `source: "fork"`, and to describe two ways of planning many filed tasks that both create new Claude session IDs.

Treat every recommendation here as a possibility to evaluate against the actual hook code. Confirm behavior empirically (see Verification) before changing anything, and check with Mike before acting on any finding.

Background: an Endless task ID maps to one Endless session ID, and one Endless session ID can have many Claude session IDs. The hooks maintain that mapping.

## The workflow problem

After a long session that filed many Endless tasks, each task should be planned in a fresh context. Before clearing, though, each unplanned task needs "all the relevant known context" written into it, because that context exists only in the long conversation.

Doing that for one task is easy: ask, then `/clear`. For many tasks, the question is how to give each one its context without polluting the main conversation or redoing the long session. Two approaches fit, and both may be used at different times:

| Approach | Questions during planning | Parallel context updates | Best when |
| --- | --- | --- | --- |
| A: `/branch` loop | Yes | No, one task at a time | Planning needs back-and-forth with Mike |
| B: `/subtask` fan-out, then plan | Yes, at planning time | Yes | Many tasks; context updates need no input |

## Approach A: the /branch loop

`/branch` copies the conversation so far and switches the running process into the copy, leaving the original intact. Each task gets its own branch, so the original never accumulates the per-task "update context" exchanges.

1. `/rename filing-session` once in the original, so it can be resumed by name.
2. `/branch <name>`, for example `/branch task-12`. The name is any label for the `/resume` picker; nothing interprets it as an Endless task ID. Without a name, Claude Code names the branch after the first prompt.
3. Ask: "Make sure task 12 has all the relevant known context for this task."
4. `/clear`, then plan task 12 interactively. Questions work normally here.
5. `/resume filing-session` to return to the original.
6. Repeat for the next task.

A lighter variant skips `/branch`: ask for the context update in the main session, run `/clear main`, plan, then `/resume main`. `/clear` saves the previous conversation, so nothing is lost. The cost is a short exchange added to the main conversation per task.

Session effect per loop iteration: two new Claude session IDs (one from `/branch`, one from `/clear`), then `/resume` reactivates the original ID.

## Approach B: /subtask fan-out, then plan

`/subtask <task>` spawns a forked subagent: a background subagent that inherits the full conversation, works while the main session continues, and returns its result to the main conversation. Several can run at once.

1. In the main session, run one per task, for example `/subtask Update task 12 with all the relevant known context from this conversation`.
2. Wait for all results to come back.
3. `/clear` (or start a fresh session) and plan each task interactively, one at a time.

Why this still allows questions: the subagents only do the context update, which needs no input. Planning happens afterward at Mike's prompt. Subagents themselves should not be given work that needs to ask Mike anything, since they run in the background.

Trade-offs to check:

- Several subagents write to the Endless task store at the same time. Confirm the store and its CLI or MCP tools tolerate concurrent writes.
- Each subagent carries the whole conversation, so token cost scales with the number of tasks.
- How a forked subagent appears to hooks is not documented in what was read. It may or may not fire `SessionStart` or get its own session ID; verify before relying on either.

Related commands not used here: `/fork` copies the conversation into a separate background session (when agent view is off, it starts a forked subagent instead). `/rewind` can restore a cleared conversation within the same process.

## Session IDs and transcripts by command

`/branch` and `/clear` each create a new Claude session ID and a new transcript file; `/resume` reactivates an existing one. Transcripts are stored as JSONL at `~/.claude/projects/<project>/<session-id>.jsonl`. Their line format is internal and changes between versions, so hooks should use the `transcript_path` field from hook input rather than parsing assumptions.

| Command | New session ID | Transcript | Same process | Documented hook |
| --- | --- | --- | --- | --- |
| `/branch [name]` | Yes; confirmation prints both new and original IDs | New `.jsonl` holding a copy of history up to the branch point; original unchanged on disk | Yes; "allow for this session" grants carry over | `SessionStart`, `source: "fork"` |
| `claude --resume/--continue --fork-session` | Yes | New copy | No; grants must be re-approved | `SessionStart`, `source: "fork"` |
| `/fork` | Yes (separate background session) | New copy | No | `SessionStart`, `source: "fork"` |
| `/clear [name]` | Yes; previous session saved | New, empty | Yes | `SessionStart`, `source: "clear"`; `SessionEnd` has a `clear` reason |
| `/resume <name or id>` | No; switches to an existing ID | Existing file | Yes | `SessionStart`, `source: "resume"`; `SessionEnd` has a `resume` reason |
| `/subtask <task>` | Not documented in what was read | Not documented | Subagent in same process | Not documented |

With `/branch`, in-flight background subagents and Bash commands keep running and their output appears in the new branch, not the original. A Remote Control connection also follows into the branch.

## Hook events: SessionStart sources and SessionEnd reasons

`SessionStart` input carries a `source` field. Documented values:

| `source` | Fires on |
| --- | --- |
| `startup` | New session |
| `resume` | `--resume`, `--continue`, or `/resume` |
| `clear` | `/clear` |
| `compact` | Auto or manual compaction |
| `fork` | A new session forked from an existing one: `--fork-session` with `--resume` or `--continue`, the `/fork` background copy, `/branch`, or a conversation moved to the background |

`SessionEnd` reasons: `clear`, `resume`, `logout`, `prompt_input_exit`, `other`. There is no branch- or fork-specific reason, so it is unknown whether the original session receives a `SessionEnd` (perhaps as `other`) when `/branch` switches away from it.

Common hook input includes `session_id` (described only as the current session identifier) and `transcript_path`. The docs read do not say whether a `fork` start includes the parent session's ID.

## Implications for Endless session tracking

The main risk is orphaned Claude session IDs: a `fork` or `clear` start arrives with a new `session_id` that the hooks cannot link to an Endless session. Questions for the reviewing session to answer from the hook code:

- How does the `SessionStart` hook decide which Endless session a new Claude session ID belongs to? If it looks up the incoming `session_id` alone, `fork` and `clear` starts will have no match.
- Does the hook branch on `source` at all? `startup`, `resume`, `clear`, `compact`, and `fork` likely need different handling. `resume` should reattach an existing ID, while `clear` and `fork` add a new ID to an existing Endless session.
- What does the hook do on `SessionEnd`? If it closes the Endless link, a `/clear` mid-loop could end tracking even though work continues in the same process.
- After `/resume` back to the original in Approach A, is the original ID still marked active, or did a `SessionEnd` mark it closed?

Possible keys that survive `/branch` and `/clear`, to evaluate rather than adopt:

- An environment variable set at launch (for example an Endless session ID), visible to every hook in that process.
- A per-directory or per-worktree "current Endless session" file the hooks read and write.
- The Claude Code process itself, since `/branch`, `/clear`, and `/resume` all stay in one process. Its PID or parent PID could key a lookup.
- The transcript copy: a branch transcript contains the copied history, which may hold earlier session IDs. The format is internal and version-dependent, so this is the most fragile option.

`--fork-session` and `/fork` run in a separate process, so a process-based key would not carry over for those; an environment variable or file might.

## Verification

Run a temporary logging hook alongside the existing Endless hooks, then exercise each command and compare what arrives. Merge it into the existing hooks config rather than replacing that config.

```json
{
  "hooks": {
    "SessionStart": [{ "hooks": [{ "type": "command", "command": "jq -c '{hook_event_name, source, session_id, transcript_path}' >> ~/hook-log.jsonl" }] }],
    "SessionEnd":   [{ "hooks": [{ "type": "command", "command": "jq -c '{hook_event_name, reason, session_id}' >> ~/hook-log.jsonl" }] }]
  }
}
```

To find fields not listed in the docs, such as a parent session ID, temporarily log the full input with `jq -c '.'` instead.

Test sequence, noting the IDs `/branch` prints:

1. Start a session and `/rename hooktest`.
2. `/branch hooktest-b`. Expect `SessionStart` `fork` with a new ID. Check whether the original got a `SessionEnd`.
3. `/clear`. Expect `SessionEnd` `clear`, then `SessionStart` `clear` with another new ID.
4. `/resume hooktest`. Expect `SessionStart` `resume` with the original ID.
5. `/subtask` with a trivial task. Record whether any session events fire and with what ID.
6. `claude --continue --fork-session` from a shell, for the separate-process case.

After each step, also check what the Endless hooks recorded: which Endless session the new ID was linked to, if any.

## Open questions

- Does `SessionStart` with `source: "fork"` include the parent session's ID in any field?
- Does the original session receive a `SessionEnd` when `/branch` switches away from it, and with which reason?
- Do `/subtask` forked subagents fire `SessionStart`, and do they get their own session IDs?
- Does the Endless task store handle concurrent writes from several subagents safely?

## Sources

- [Claude Code commands reference](https://code.claude.com/docs/en/commands.md): `/branch`, `/fork`, `/subtask`, `/clear`, `/resume`, `/rewind`
- [Manage sessions](https://code.claude.com/docs/en/sessions.md): branching, transcript storage, what `/branch` inherits
- [Hooks reference](https://code.claude.com/docs/en/hooks.md): `SessionStart` sources, `SessionEnd` reasons, common input fields
