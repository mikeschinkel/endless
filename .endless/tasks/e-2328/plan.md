# Plan: show tasks waiting for the user first in the session monitor

All changes are in the `session status` renderer (`internal/sessionstatuscmd`), which draws both the one-shot table and `--monitor`. A small part is in `internal/taskrow` and `internal/monitor`.

## 1. Which tasks wait for the user

Add a predicate `SessionStatusRow.AwaitsUser()` in `internal/monitor/session_status.go`. It is true when the task's status is in `taskstatus.AwaitsUser` (unverified, unlanded, unreviewed, submitted). For `submitted` it is true only when a live session holds the task (`IsFocal || InFlight`). That separates a planning session that attached its plan and is waiting for approval from a task that was filed with a plan and never picked up. Every caller reads this predicate. Nothing tests status names directly.

## 2. The "not marked complete yet" cue in the phase column

Today the phase column (`phaseChar` → `taskrow.PhaseChar`) shows ✓ when the task's status is terminal, and otherwise one character per phase. Add a third state: when `AwaitsUser()` is true, the column shows ☐ (U+2610 BALLOT BOX), which means "the agent has finished; the user has not marked it complete". The order is: ✓ terminal, then ☐ waiting, then the phase character. The row's action icon (● ↑ ↩ ⟳ ☑ » …) is not changed.

`taskrow.PhaseChar` takes the waiting state as an input. `project status` passes false, so its output does not change. `buildLegend` adds `☐ awaiting you` when any rendered row shows the glyph. It reads the glyph through `phaseChar`, the same way it reads column four through `columnFourMark`. ☐ is East Asian Ambiguous width, so a width assertion is added next to the ones for ◆ and ⊙.

## 3. Sorting

In `sortRows`, a new key sits between the `referenced` sink and the action rank. Rows where `AwaitsUser()` is true sort ahead of every other row except the board's own task (● this), whatever their decoration. Within the waiting rows, and within the others, the existing keys (action, prominence, phase, id) apply unchanged. `taskrow.Action`'s order is not changed.

## 4. Intensity

`rowIntensity` never dims a row where `AwaitsUser()` is true: not when another session holds it (⟳), not when it is the parent, and not in phase later or maybe. Like ◆, it yields normal weight, not bold.

## 5. `unlanded` stops reading ⁇

`taskrow.Classify` has no case for `unlanded`, so such a row falls through to ⁇ unknown. Add an action `Land` ("land"). It is ranked right after `Verify`, with its own one-column glyph, and `unlanded` maps to it. `project status` shares `Classify` and gets the same fix.

## 6. Column four for tasks whose deliverable is outcome text

For a row whose type declares `Deliverable == DeliverableOutcome` (research and brainstorm today, chosen through the property per ED-1623), `AnnotateSessionStatusUnsettled` sets `Unsettled` only from uncommitted user files in the task's worktree (`UnsettledDetail.Modified`). It does not count unlanded commits or Endless's auto-managed ledger files. Uncommitted files are always known, so `UnsettledKnown` is true for these rows, and they never show ~. ⊙/blank keeps its current status-based rule. Epic rows (descendants deliverable) and landed-deliverable rows are unchanged.

## Tests

Table tests in `internal/sessionstatuscmd` cover:
- the phase column for each status in the group, with and without a live session;
- sort order: waiting rows above ↑ ↩ ⟳ and non-waiting rows, below ● this;
- no dimming for in-flight, parent and later/maybe waiting rows;
- the legend entry;
- the glyph's width.

`internal/taskrow` tests cover `unlanded` → Land. `internal/monitor` tests cover the outcome-deliverable unsettled rule, using the `taskUnsettledVerdict` seam.
