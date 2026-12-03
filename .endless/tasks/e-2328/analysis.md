# Analysis

## Answered in planning (Mike)

- **Which statuses count as waiting: the `taskstatus.AwaitsUser` group, with `submitted` counting only when a live session holds the task (Q1-C).** The whole group would have moved every filed-but-unspawned plan to the top of each board it appears on. Without `submitted`, a planning session waiting for approval would not have moved up. The live-session condition marks exactly the "an agent finished and is waiting for you" cases in every lane.
- **The cue is a glyph in the phase column, next to the ✓ it already shows for a terminal task, meaning "not marked complete yet" (Mike's design).** I had offered four options that replaced or added to the action icon, including replacing ● this. Mike rejected them all: changing the icon throws away the row's role (this, parent, from, doing), and my claim that only one option answered "is this session done?" was wrong. The phase column already answers "is this finished?" with ✓, so its "not yet" state belongs there. A waiting task's phase matters little next to the fact that it is waiting, so displacing the phase character costs little.
- **For tasks whose deliverable is outcome text, ◆ means only uncommitted files in the worktree (Q3-C).** Unlanded commits say nothing about whether such a task is done, but uncommitted files in its worktree are still worth seeing. The accepted cost: ◆ means something narrower on these rows than on landed-deliverable rows, and a `completed` research row with stray files stays undimmed.

## Decided without asking

- **`project status` keeps its own sort, and its phase column does not get ☐.** The task names the session monitor. The only change `project status` sees is that `unlanded` reads "land" instead of ⁇, because the two views share `taskrow.Classify`.
- **`--tree`, `--graph` and `--json` are unchanged.** JSON already carries the status.
- **Waiting rows sort first, after only the board's own task, even ahead of ↑ parent and ↩ from.** That is what "first" in the title asks for. Their icons stay, so the parent and from roles are still readable.
- **Glyph ☐ (U+2610).** It reads as an unchecked ✓ and is not otherwise used on the board. ☑ verify is its checked counterpart in the action column, which fits.
- **`unlanded` gets its own "land" action rather than reusing ☑ verify.** Landing is a different act from verifying, the same reason » review is separate from ☑ verify.
- **Auto-managed ledger files don't count toward ◆ on outcome-deliverable rows.** `worktree land` commits them on the user's behalf, so they are not the user's loose ends.
- **Code tests the `AwaitsUser` group and the `Deliverable` property, never status or type names (ED-1623).**
