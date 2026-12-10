# First-pass open questions (not decided)

Written 2026-10-11 by the E-2250 session, against the code as it stood then. Nothing here is decided. The recommendations are one session's first read, and every question below still goes to Mike. Re-check the code before relying on any reference.

## Q1. What should an epic's stored status be?

Today an epic's status is derived from its children (internal/events/epic_derivation.go, ladder in taskstatus.DerivationPrecedence). ED-1612 calls the four epic states display names, but does not say whether the stored status follows them.

| Option | Pros | Cons |
|---|---|---|
| A. Keep the child-derived status; compute the display state separately | No change to derivation | Every reader of status (`task list --status`, `task next`, the claim handoff) still calls an epic with a strategy `unplanned`, so one epic has two states depending on where you look |
| B. Change derivation so the stored status matches the display: unplanned / submitted / underway / completed | One state everywhere | An epic never reaches `ready`, so `task approve` no longer records a review of an epic's strategy |

First-pass recommendation: B.

## Q2. How does an epic in `revisit` display?

`revisit` on an epic means its strategy is being reconsidered; sessions on its children are paused until they confirm whether to continue.

| Option | Pros | Cons |
|---|---|---|
| A. The pencil, like unplanned | Points at the act needed: rework the strategy | Does not show that child sessions are paused |
| B. Its own glyph | Tells a strategy under review apart from one never written | Adds a fifth epic state beyond the four ED-1612 lists |

First-pass recommendation: A.

## Q3. Which glyphs for submitted, underway and complete?

Shared by epics and groups; the type letter and the section say which type a row is. Every glyph must measure one column (TestGlyphsAreSingleWidth in internal/taskrow).

| Option | Pros | Cons |
|---|---|---|
| A. □ ◧ ■ (empty, half, full square) | Reads as progress; a box suggests a container | □ looks like ☐, the status glyph for `unreviewed` |
| B. ○ ◐ ● (circles) | Reads as progress | ○ already means `unplanned`; ● already means `ready` and "this session's task" |
| C. ◇ ◈ ◆ (diamonds) | ◆ already means `completed` | ◇ already means primed |

First-pass recommendation: A.

## Q4. What happens when an agent gives an epic a plan?

ED-1610 says "typically never a plan".

| Option | Pros | Cons |
|---|---|---|
| A. Accept it silently | No friction for the rare epic that needs a plan | Agents habitually write plans, so the epic/todo confusion ED-1610 targets returns through `--plan` |
| B. Accept it, with a notice pointing at `--objective` / `--strategy` | Steers agents without blocking | Agents can ignore a notice |
| C. Refuse it from an agent; a user can bypass | Enforces ED-1610's distinct names | Even the rare legitimate epic plan needs Mike to file it |

First-pass recommendation: B.

## Q5. Does an existing epic's plan satisfy the claim/spawn gate until it is sorted?

| Option | Pros | Cons |
|---|---|---|
| A. Yes, a legacy plan counts | No epic with a plan is blocked while the sort waits on Mike's approval | A legacy epic can be started with no objective for as long as nobody sorts it |
| B. No, the gate is strict | Every claimed epic has both rows | Claiming an epic that has a plan (for example a coordinator handoff) is refused until its rows are written |

First-pass recommendation: B, since the sort is part of this task. Note that E-2301 has since changed how the plan gate treats epics; re-read it before settling this.

## Leanings the first pass did not turn into questions

Each of these is unconfirmed and goes to Mike with the questions above.

- The type is `group`, label "Group", type letter G, with the same type properties as epic: it lands, it is never auto-spawned, and it needs no verify suite.
- A group can be claimed and spawned without a plan, with a claim handoff that says to coordinate only.
- `objective` and `strategy` are task_content rows, set with `--objective[-file]` and `--strategy[-file]` on `task add` / `task update` and `epic add` / `epic update`. No `endless group` alias; `--type group` files one.
- A container is underway once any child is underway or further along (including verify, review, or done while others are not), and complete when every child is done and it has at least one child. With no children it is submitted, or unplanned for an epic missing an objective or strategy.
- Adding or moving a task is refused when it would put an epic under a group or a group under an epic (ED-1611).
- The four sections go in `project status`, and so in `project monitor`, which renders it; Mike said "project status and project monitor". `session status` gets the container glyphs but no sections. ED-1612's accepted text says "session monitor", which was the E-2250 session's wording mistake and may need correcting.
- This task does not wait on E-2252: objective and strategy show under `--all-fields` like the plan, and follow E-2252's rule once it lands.
- For the sort, the agent gives Mike a table proposing epic or group for each open epic before retyping any.

## Raised since the first pass

- E-2504 plans "group projects" that hold cross-project tasks. The word "group" may then name two different things; decide whether the type name needs to change.
