# Using Endless in a Claude Code Session

This guide tells a Claude Code session how to work with Endless on a tracked project.

## What Endless is

Endless is a project awareness tool. It tracks **what you're working on**, **why**, and **whether you declared your intent** before making changes. It provides:

- A **task tree** — hierarchical items representing what needs to be done.
- **Decisions** as first-class artifacts — rationale that lives alongside tasks.
- **Per-task git worktrees** — your work happens in an isolated branch, not on `main`.
- **Session tracking** — records which Claude session is working on which task.
- **Enforcement** (optional) — a hook that can block Write/Edit until you claim a task.

## Status

Endless is in active development — paving the cowpaths. Expect rough edges, expect change. Your honest feedback on friction makes Endless better. When something is wrong or surprising, say so. When something is missing, file a task (`endless task add ...`).

## The happy path

When your user gives you a task ID:

1. `endless task show <id> --all-fields` — read the task and any attached plan.
2. `endless task claim <id>` — claim the task. This automatically creates a git worktree at `.endless/worktrees/e-<id>/` for your work. Every task gets its own worktree so multiple sessions can work in parallel without stepping on each other, and `main`'s working tree stays clean.
3. Get into the worktree:
   - **`/cd <worktree-path>`** — the primary move for a Claude Code session. `task claim` prints the exact `/cd` line; running it changes Claude's own working directory, so every later tool (Read/Write/Edit, and a fresh Bash) defaults to the worktree instead of main. Do this once, right after claiming, and you no longer have to qualify paths to avoid editing main by accident. Pass an **absolute** path — `/cd` does not expand `~` or `$(...)`, and the first `/cd` into a directory prompts you to trust it.
   - `cd "$(endless worktree for-task <id>)"` moves only the Bash shell's cwd, not Claude's — file tools still default to main. Prefer `/cd`.
   - run `eval "$(endless shell-init)"` once per shell, then `esu` to cd to your session's worktree *and* export `ENDLESS_SESSION_ID` so subsequent endless commands route through the worktree's source (not the global install). `esu` is complementary to `/cd`: it handles session routing, `/cd` handles Claude's working directory. See **Shell helpers** in `endless guide orchestration`.
4. Do the work in the worktree.
5. **Commit your work on the task branch** — `git commit -m "E-<id>: what changed"` from inside the worktree. Endless does not do this for you: it auto-commits only its own files (`verbs.jsonl`, ledger entries, document mirrors), so uncommitted source makes `worktree land` refuse and leaves your changes stranded. For the exact `git add` (which paths to *exclude*), see **Committing your work** in `endless guide orchestration`.
6. When implementation is complete:
   - `endless task update <id> --status unverified` — or, for a **research or brainstorm** task, `endless task update <id> --status unreviewed --outcome "..."`, since those deliver an outcome to be read rather than behavior to be tested, **and**
   - In your reply to the user, include **how to test**: the specific commands, files, or UI actions that verify the change. Don't just say "ready" — say "ready; verify by running X then checking Y." The user shouldn't have to ask.
7. Report completion to your user{{if .report_gate}} with the task ID. Write the reply you mean to send to a file, run `endless task report <id> --draft-file <path>`, and send that command's output verbatim as your entire message — an adversarial minimizer edits your indulgent "showing your work" replies down to just what the user needs, and a Stop hook enforces both halves. See **Reporting to your user** in `endless guide tasks`.{{else}}.{{end}}
8. **Do not mark `confirmed` yourself.** Only your user does that, after verifying. **Do not mark a research or brainstorm task `completed` yourself** either — leave it at `unreviewed` for your user to read.

When implementation is verified **and your user has told you to land it** — never on your own initiative; see **Landing the work** in `endless guide orchestration` — land the work with `endless worktree land <id>` (auto-commits endless-managed files — **not yours; see step 5** — rebases onto main, fast-forwards, then retains the worktree and its branch; they're cleaned up automatically after a grace period rather than removed immediately).

## Task statuses

<!-- BEGIN canonical:docs/status-lifecycle.mmd — edit the canonical file, then re-sync; do not hand-edit here -->
```mermaid
%% Canonical task status lifecycle.
%%
%% GENERATED, in part. The states and edges below are rendered from the
%% transition table in internal/taskstatus/transitions.go — the table is the
%% source of truth, this picture is its artifact. Do not hand-edit inside the
%% BEGIN/END generated markers; edit the Go table and run `just lifecycle-index`.
%% `just lifecycle-check` exits non-zero when the committed artifact has drifted,
%% and `just test` asserts the same thing, so a table edited without
%% regenerating fails the suite rather than shipping a picture that lies.
%%
%% This preamble is hand-written and survives regeneration, the same split
%% `just guide-index` uses for docs/guide/index.md.
%%
%% Embedded byte-identically in README.md and docs/guide/index.md between
%% <!-- BEGIN canonical:docs/status-lifecycle.mmd --> / <!-- END ... --> markers;
%% `just lifecycle-index` rewrites those copies too, and
%% tests/test_status_lifecycle_sync.py asserts all three stay in step.
%%
%% Two things this diagram deliberately does not draw:
%%   - Blocking. It is the `blocked_by` relation, computed from the blocker's
%%     own status, never a state a task sits in. There is no `blocked` status.
%%   - Epic status. It is derived from an epic's children and written directly,
%%     so an epic can arrive at any of its ladder's statuses from any other.
%%     Drawing that would be drawing the derivation algorithm, not a lifecycle.
%%
%% BEGIN generated: rendered from internal/taskstatus/transitions.go
stateDiagram-v2
    [*] --> unplanned
    [*] --> submitted

    %% Planning and review — approval records that the user reviewed the plan
    unplanned --> submitted: agent submits — plan attached
    submitted --> ready: user approves
    submitted --> unplanned: user sends back — the plan is not sufficient
    revisit --> submitted: agent re-submits

    %% Re-plan — a material plan edit on a reviewed task drops its approval
    ready --> submitted: system resets on a material plan edit

    %% Claiming — `task claim` and `task spawn` promote any of these in place
    ready --> underway: session claims
    submitted --> underway: session claims
    unplanned --> underway: session claims
    revisit --> underway: session claims

    %% Implementation lane — work whose deliverable is testable behavior
    underway --> unverified: session reports implementation done (todo/bugfix/release)
    unverified --> confirmed: user verifies (todo/bugfix/release)
    unverified --> assumed: agent believes done, verify on use (todo/bugfix/release)
    underway --> confirmed: user verifies work still in flight (todo/bugfix/release)
    underway --> assumed: agent believes done, verify on use (todo/bugfix/release)

    %% Landing — a passing user verify unlocks the land, and the land settles it
    unverified --> unlanded: user passes verify in their own context (todo/bugfix/release)
    unlanded --> assumed: user lands the work (todo/bugfix/release; delivery land)
    unlanded --> unverified: system resets when the branch moves past the passed commit, or a later user verify fails (todo/bugfix/release)

    %% Post-land — a land with post-land items open holds the task until they settle
    unlanded --> landed: user lands the work with post-land items open (todo/bugfix/release; delivery land)
    landed --> assumed: system settles when no post-land item is open (todo/bugfix/release)
    landed --> underway: user approves a reopen for code the post-land work needs (todo/bugfix/release)

    %% Submitting — work delivered outside Endless waits on whoever merges it
    unlanded --> awaiting: user submits the work (todo/bugfix/release; delivery pr/upstream)
    awaiting --> underway: system records a review asking for changes (todo/bugfix/release; delivery pr/upstream)
    awaiting --> merged: system records the merge (todo/bugfix/release; delivery pr/upstream)
    awaiting --> declined: system records a close without merge (todo/bugfix/release; delivery pr/upstream)

    %% Findings lane — work whose deliverable IS the outcome text
    underway --> unreviewed: agent delivers the findings as an outcome (research/brainstorm)
    ready --> unreviewed: agent delivers the findings as an outcome (research/brainstorm)
    unreviewed --> completed: user reads the outcome and accepts it (research/brainstorm)
    underway --> completed: agent delivers the findings as an outcome (epic)
    ready --> completed: agent delivers the findings as an outcome (epic)

    %% Reopening — the work is not settled after all
    unplanned --> revisit: agent reopens — needs re-evaluation
    submitted --> revisit: agent reopens — needs re-evaluation
    ready --> revisit: agent reopens — needs re-evaluation
    underway --> revisit: session hands the task back
    unverified --> revisit: user reopens — verification failed
    unlanded --> revisit: user reopens — the verified work is wrong after all
    landed --> revisit: user reopens — landed work found wrong
    awaiting --> revisit: user reopens — the submitted work is wrong after all
    unreviewed --> revisit: user reopens — the outcome needs more work
    confirmed --> revisit: user reopens — finished work found wrong
    assumed --> revisit: user reopens — finished work found wrong
    merged --> revisit: user reopens — finished work found wrong
    completed --> revisit: user reopens — finished work found wrong

    %% Declining — an active decision not to do (or not to keep) the work
    unplanned --> declined: user declines
    submitted --> declined: user declines
    ready --> declined: user declines
    underway --> declined: user declines
    revisit --> declined: user declines
    unverified --> declined: user declines — the reported work is not being kept
    unlanded --> declined: user declines — the reported work is not being kept
    landed --> declined: user declines — the reported work is not being kept
    unreviewed --> declined: user declines — the reported work is not being kept
    confirmed --> declined: user declines — the reported work is not being kept
    assumed --> declined: user declines — the reported work is not being kept
    merged --> declined: user declines — the reported work is not being kept
    completed --> declined: user declines — the reported work is not being kept

    %% Obsoleting — no longer needed, and nothing replaced it
    unplanned --> obsolete: user retires — it no longer needs doing
    submitted --> obsolete: user retires — it no longer needs doing
    ready --> obsolete: user retires — it no longer needs doing
    underway --> obsolete: user retires — it no longer needs doing
    revisit --> obsolete: user retires — it no longer needs doing
    unverified --> obsolete: user retires — the reported work is no longer in use
    unlanded --> obsolete: user retires — the reported work is no longer in use
    landed --> obsolete: user retires — the reported work is no longer in use
    awaiting --> obsolete: user retires — the reported work is no longer in use
    unreviewed --> obsolete: user retires — the reported work is no longer in use
    confirmed --> obsolete: user retires — the reported work is no longer in use
    assumed --> obsolete: user retires — the reported work is no longer in use
    merged --> obsolete: user retires — the reported work is no longer in use
    completed --> obsolete: user retires — the reported work is no longer in use

    %% Superseding — something else took the work over
    unplanned --> superseded: user supersedes — another task took it over
    submitted --> superseded: user supersedes — another task took it over
    ready --> superseded: user supersedes — another task took it over
    underway --> superseded: user supersedes — another task took it over
    revisit --> superseded: user supersedes — another task took it over
    landed --> superseded: user supersedes — another task took it over
    awaiting --> superseded: user supersedes — another task took it over

    %% Reversal — reconsidering an abandonment decision
    declined --> unplanned: user reconsiders
    obsolete --> unplanned: user reconsiders
    superseded --> unplanned: user reconsiders
    declined --> submitted: user reconsiders a task that has a plan
    obsolete --> submitted: user reconsiders a task that has a plan
    superseded --> submitted: user reconsiders a task that has a plan

    %% Terminal — the work is over, one way or another
    confirmed --> [*]
    assumed --> [*]
    merged --> [*]
    completed --> [*]
    declined --> [*]
    obsolete --> [*]
    superseded --> [*]
%% END generated
```
<!-- END canonical:docs/status-lifecycle.mmd -->

| Status        | Meaning                                                                                                       |
|---------------|---------------------------------------------------------------------------------------------------------------|
| `unplanned`  | Not yet planned — where every task filed without a plan starts. Not claimable or spawnable until it has a plan: attach one with `task update <id> --plan-file <path>` (moves the task to `submitted`). |
| `submitted`   | Planned, not yet reviewed — where a task filed with a plan starts, and where attaching one moves an `unplanned` task. Claimable and spawnable as it stands. A human may run `task approve <id>` to reach `ready`. |
| `ready`       | Planned and reviewed: a human approved the plan. Approval is a review record, not a permission — `task claim` and `task spawn` accept `submitted` exactly as they accept `ready`. |
| `underway` | A session has claimed the task and is working on it. Set automatically by `task claim`.                        |
| `unverified`      | Implementation done, awaiting verification. **Still blocks dependents.**                                       |
| `unlanded`    | The user's own `endless task verify` passed at a recorded commit; only the land is left. Set only by that command, run by the user — never by an agent, and never by an agent's own verify run. `worktree land` lands a `todo`/`bugfix` task only from here, and settles it as `assumed`. Any commit to the branch after the pass (other than Endless's own ledger files) returns it to `unverified`. **Still blocks dependents** — the work is not merged yet. |
| `landed`      | The work landed with **post-land** plan items still open — work that needs the landed, installed result and produces no code. Set only by `worktree land`, in place of `assumed`. Frozen apart from those items: a post-land reconcile (`endless task reconcile <id>` on the landed task) records their verdicts, and the one that leaves none open moves it to `assumed` by itself — never by hand, and never to `confirmed`. When the post-land work needs code, the user approves reopening it in place (`endless task reopen <id> --by user`, back to `underway`) to verify and land again. **Still blocks dependents** — the work is not finished. See `endless guide tasks/post-land`. |
| `awaiting`    | The work was submitted outside Endless — a pull request for the user's team, or upstream to a maintainer — and waits on them to merge or close it. Only a task whose **delivery** submits externally (`pr`, `upstream`) reaches it, from `unlanded`, by the user's `endless worktree push`. `endless pr sync` records what happened: a merge moves it to `merged`, a close without merge to `declined` (the closer's words kept as its `denial`), and a review asking for changes back to `underway`. **Still blocks dependents** — the work is not merged. See **Delivery** in `endless guide tasks`. |
| `unreviewed`  | Research/brainstorm outcome written, awaiting the user's read — the review lane's counterpart to `unverified`. Those two types reach `completed` only through it, so a session cannot declare its own findings finished. **Still blocks dependents**, and more sharply than `unverified`: the deliverable is information other tasks consume. Refused on `todo`/`bugfix`, which are gated by `unverified` instead. |
| `confirmed`   | Verified and done. **Unblocks dependents.** Only the user confirms.                                            |
| `assumed`     | Believed complete, will verify when used naturally. **Unblocks dependents.**                                   |
| `merged`      | The external party merged the submitted work: the terminal of a `pr` or `upstream` delivery, as `assumed` is of a land. **Unblocks dependents.** |
| `completed`   | Findings work is done and accepted — the terminal of the review lane, as `confirmed`/`assumed` are of the verification lane. **Unblocks dependents.** Research and brainstorm reach it only through `unreviewed`, and only with an outcome. Epics reach it directly, self-completing from their children. `todo`/`bugfix` never reach it at all: completed-eligibility is a rule about task TYPE, not about the title's verb, and implementation work terminates via `confirmed`/`assumed`. |
| `revisit`     | Needs re-evaluation before it can proceed — either a partial plan that no longer holds, or work that shipped and turned out wrong. Reopening your own landed work lands here. |
| `declined`    | Active decision not to do this. Requires `--reason`.                                                           |
| `superseded`  | Another task took the work over. Set by `task supersede <old> --by <new>`, which records the `superseded_by` relation and this status in one step — and refused without that relation, because `superseded` names a successor and needs one to name. Also requires a reason (`--outcome` on `task supersede`, stored as the reason): the relation says WHAT took the work over, not WHY it was handed on, and a later reader needs both. An unreported task only: work already reported keeps the status it earned, and the relation rides alongside it (`assumed (superseded by E-101)`). |
| `obsolete`    | No longer needs doing — out of date, or superseded by something newer. Requires a reason (`--reason`), as every abandonment does. It covers work that was worth doing when it was filed and has since been overtaken, not only work that was never worth doing; the active decision *not* to do work that would still be worth doing is `declined`, a different fact. The axis is **whether anything replaced it**, not whether it shipped — shipped code being *deleted* is obsolete in the plainest sense, and the landing record keeps the fact that it shipped. When something DID take over, record that instead: `task supersede <old> --by <new>`, which holds the status and adds a `superseded_by` relation. |

The agent sets `submitted` (via `task submit`, or by attaching a plan); a human sets `ready` (via `task approve`) to record that they reviewed the plan. **Approval is optional and gates nothing:** spawn and claim check only the plan and open questions (below), so a `submitted` task can be spawned without approving it first. What approving changes is the board — `session status` shows `submitted` as ⚑ approve and `ready` as ▶ do, or, while a question is still waiting on the user, as ⚐ act and ¿ answer. Submitting also proposes the task's two ratings — **complexity** and **risk**, each `low`/`medium`/`high` — and approving ratifies them: `task submit` and `task approve` are both refused while either is unrated, and take `--complexity`/`--risk` to set them. An agent attaching a plan must rate in the same call, or the promotion to `submitted` is refused; a task a person files with a plan is rated by the `rater` background job. Ratings never move status. See **Ratings** in `endless guide tasks`.

`task add` files a new task as `unplanned`, or `submitted` when it is filed with a plan, unless you pass an explicit `--status`. **A `todo` or `bugfix` is filed with a plan** of at least 128 characters — `task add` refuses one without, and so does a bare `task add` (whose type defaults to `todo`) — because only a plan task gets a session that plans it. **Work nobody has planned yet is filed as a plan task** (`--type plan --brief`; see `endless guide tasks/planning`), and research, brainstorm and epic tasks need no plan to be filed. What a task needs is a plan **before anyone starts it**: `task claim` and `task spawn` refuse a task with no plan, and a task with any open question (`endless question ask`), and the refusal names the way forward. Those two are the whole gate — status is not part of it, beyond a settled task needing reopening first. See `endless guide tasks`.

**A description edit never changes status.** The description says what the task is; the plan is the spec. **A material plan edit on a `ready` task returns it to `submitted`**, because what was approved changed. An identical or whitespace-only rewrite is a no-op, and `--keep-status` suppresses the reset for a typo- or formatting-only edit. From `underway` on, a plan edit records what the work became and infers nothing.

**`--keep-status` holds the status across every auto-transition.** `task update` infers a status change from what you edited in two places — attaching a plan promotes an `unplanned` task to `submitted`, and a material plan edit returns a `ready` task to `submitted`. A complexity/risk rating edit infers nothing. `--keep-status` suppresses both: the status you see is the status you keep. Use it when the edit is not a re-spec — a typo fix, or appending to a plan on a task deliberately parked at an unapproved status. It cannot be combined with `--status` (the call is refused): naming a status is already the explicit way to say what it should be, and it beats every inference on its own. Editing the plan text of a task that is already finished infers nothing at all: recording what shipped is not reopening it, and reopening stays the explicit `--status revisit`. See `endless guide tasks`.

Use `assumed` (not `unverified`) when the only way to test the work is by using it in a downstream task — set `--outcome` explaining what was done and how confidence was established.

**`task update --status` enforces the lifecycle above.** A status change that is not an edge of the diagram is refused, and the refusal lists the statuses that ARE reachable from the current one — so the next move is in the message. Three further rules apply to an agent (a person at a terminal is exempt from all three): a session may not set `underway` or `unverified` on a task it does not hold; `unverified` requires that some session claimed the task, because "implementation done" about work nobody picked up is not a status, it is a mistake; no agent may set `unlanded`, which records the user's own passing verify; and no agent may set `landed`, which only the land sets. There is no `--force`: the fix is to correct the call.

## Task phases

| Phase    | Meaning                                                                                                                              |
|----------|--------------------------------------------------------------------------------------------------------------------------------------|
| `urgent` | Time-critical priority; takes precedence over `now`. Use sparingly.                                                                  |
| `now`    | Current priority.                                                                                                                    |
| `next`   | Up next.                                                                                                                             |
| `later`  | Future work, not urgent — **committed to do eventually**.                                                                            |
| `maybe`  | Considered but not committed — **may or may not be done**. Distinct from `later`. Promote to `now` or `next` when decided.           |

Don't conflate blocked ("will do when X resolves") with `maybe` ("might do at all"). Blocked is not a status — it is the `blocked_by` relation, and a blocked task keeps whatever status it had.

## Blocking semantics

When task A is blocked by task B (`endless task block A --by B`):

- B in `unverified` → A is **still blocked**. Unverified means "not yet trusted."
- B in `unlanded` → A is **still blocked**. Verified, but not merged yet.
- B in `landed` → A is **still blocked**. Merged, but its post-land items are still open.
- B in `awaiting` → A is **still blocked**. Submitted, but nobody has merged it yet.
- B in `unreviewed` → A is **still blocked**, and this is the sharper case: B's deliverable is information A would consume, and nobody has read it yet.
- B in `confirmed`, `assumed`, `merged` or `completed` → A is **unblocked**.
- B in `declined` or `obsolete` → A is **unblocked**.

{{if .releases}}A `release` task is gated the same way by every task that `ships_in` it: it cannot start until they are all finished. This project releases, so new `now` work joins the open release automatically; see **Release tasks** in `endless guide tasks`.
{{end}}In `task show`, blocking relations appear in the **This task:** section, where each row opens with a directional phrase that names what the current task does: a `Blocked by:` row points to a task that blocks this one, a `Blocks:` row points to a task this one blocks, each tagged with the related task's `[status]` — which tells you whether a blocker is still active (e.g. `unverified`, `unreviewed`) or resolved (`confirmed`/`assumed`/`completed`).

## Common patterns

```bash
# Find work
endless task next                                # actionable tasks, ranked
endless task active                              # underway + unverified + unlanded + landed + awaiting + unreviewed
endless task recent                              # recently updated

# Record a new task discovered during work — use the literal ID printed. File it
# as a plan task; ask your user whether to spawn its planning session now.
endless task add "Verb-first title" --type plan --cleans-up <current_id> \
    --description "..." --brief "..." --spawn|--no-spawn

# Record a decision discovered during work (links to the current task via `documents`)
# — only if it passes all three tests (real alternative, outlives the task, the user
# made it) in `endless guide decisions`; zero is normal
endless decision add "Statement of the decision" --about <current_id>

# Mark for replanning
endless task update <id> --status revisit

# Hand off to another session — a session claims ONE task for its lifetime, so
# handing off means a new session, never re-pointing yours.
endless task update <id> --status revisit        # hand the task back, then: task claim <id>
endless task spawn <id>                          # or spawn a fresh Claude session on it now

# Read a task you didn't claim — no claim needed for reads
endless task show <id> --all-fields --agent
```

## Sections

For details, run `endless guide <section>`:

- **tasks** — task CRUD reference, field semantics (title/description/text/analysis/notes/outcome), and verbs.
- **orchestration** — per-task worktrees, spawning sessions, commit-to-main policy.
- **decisions** — documenting decisions as first-class items, **including the tests for what counts as one and STRONG guidance about preference vs prohibition — read this**.
- **sessions** — recording session status snapshots (`endless session snapshot add`), the `session_statuses` row shape, when to call it, and discovery patterns for "who am I."
- **reference** — projects, SQL, snapshots, tmux integration, Go module release checks (`endless-go gomod`), file layout.
- **appendix-a** — _(user-facing appendix, deprioritize)_ commands a human runs interactively; an agent reads it only to point a user at one.

A section may have **subsections**, read with `endless guide <section>/<sub>`. They go one level deep, a section has at most seven, and each is named in its parent section at the point where it applies — this index does not list them.

Run `endless guide --list` to print the section slugs, each followed by its subsection addresses.

<!-- BEGIN generated: command/topic cross-reference (regenerate via /regenerate-guide) -->
## Where to look (command / topic → section)

Have a command or topic and need the guidance for it? Find the row, then
run `endless guide <section>`. Subcommands inherit their group's row unless
listed separately. (Generated — do not hand-edit; run `/regenerate-guide`.)

### Commands

| Command | Section | Covers |
|---|---|---|
| `correct` | appendix-a | Correcting or annotating anything the ledger tracks, user-only, through a change entry and a correction entry that records the reason. |
| `db` | orchestration | Choosing the database (--db main/sandbox) in self-dev worktrees. |
| `db restore` | reference | Recovering the database from a backup — holders, sidecars, WAL, and the reversible pre-restore copy. |
| `decision` | decisions | Decisions as first-class items; what counts as one; preference vs prohibition (read this). |
| `docs` | _(none yet)_ | the `docs` command is temporarily disabled and not covered by the guide. |
| `epic` | _(none yet)_ | the `endless epic` convenience surface (add/show/list/update over type=epic tasks) isn't covered by the guide yet. |
| `errors` | reference | Recorded errors: the session-status fault row, showing and clearing them, and the error-code catalog. |
| `git-hook` | orchestration | The Endless-Task trailer: the Git hook commands that add it to task-branch commits, and whether this checkout gets it. |
| `guide` | reference | The session guide; run `endless guide` for the index, `--list` for sections. |
| `jobs` | reference | The fire-once background job runner: firing it, reading its schedule, clearing a job's backoff. |
| `lesson` | orchestration | Recording a correction: written and committed on the main checkout, never on your branch. |
{{if .report_gate}}| `minimizer` | tasks | The minimizer's autoresearch loop — champions, variants, judge calibration, rollback. |
{{end}}| `note` | _(none yet)_ | project notes aren't covered by the guide yet. |
| `notes` | _(none yet)_ | project notes aren't covered by the guide yet. |
| `pr` | tasks | Pull requests across projects (list, status, monitor, sync) for tasks whose delivery is pr or upstream. |
| `project` | reference | Managing registered projects (register, list, status, set, rename, scan, discover, purge, unregister, ignore, unignore). |
| `question` | tasks | Open questions on a task — asking a series, answering (and saying who answered), withdrawing, rejecting, superseding, listing. |
| `rater` | tasks | The rater job that proposes complexity and risk for submitted tasks nobody rated, and running it by hand. |
| `sandbox` | orchestration | Resetting the worktree's sandbox to its seeded state (the seed-sandbox hook). |
| `session` | sessions | Recording session status; discovery (who am I); reading status. |
{{if .report_gate}}| `session turn` | sessions | Reading a session's raw draft, or one option of a paired minimization. |
{{end}}| `setup` | _(none yet)_ | hook/integration setup (claude-hook, prompt-hook, shell-helpers) isn't covered by the guide yet. |
| `shell-init` | orchestration | Shell helpers (esu/esp/esf) to enter your task's worktree. |
| `sql` | reference | Read-only SQL against the Endless DB. |
| `start` | reference | Launching Endless: its console and task-session tmux servers, each in its own terminal window. |
| `stop` | reference | Stopping Endless's tmux servers — tasks, console, or all — after every Claude in them has quit. |
| `task` | tasks | Task CRUD, field semantics (title/description/text/analysis/notes/outcome), status transitions, relations. |
| `task claim` | orchestration | Claiming a task: creates the per-task worktree and binds your session. |
| `task handoff` | orchestration | The generated handoff text for a spawned session. |
| `task plan` | tasks | Plan items — one-line, independently checkable statements of what will be true; adding, editing, withdrawing, reordering and listing them, and loading a whole set with --items-file. |
| `task reconcile` | tasks | Reconciling finished work against the plan items before a verify — verdicts, discrepancy questions and their kinds, earlier answers, and the gate on unverified, assumed and verify. |
| `task release` | orchestration | Why releasing a task is disabled — a session claims one task for its lifetime. |
| `task reopen` | tasks/post-land | Reopening a task — a finished task back to revisit, or a landed task back to underway, with the user's approval (--by user), for code its post-land work needs. |
{{if .report_gate}}| `task report` | tasks | The minimizer — write your whole draft, send its output verbatim, and the Stop hook that enforces both halves. |
{{end}}| `task spawn` | orchestration | Spawning a session on a task: foreground/background, attach verbs, coordinator pattern. |
| `task unlanded` | tasks | Which finished tasks claim to be done while their work has not reached the base branch. |
| `task unsettled` | orchestration | Why a worktree hasn't settled — modified (commit or discard) vs unlanded (land). |
| `tmux` | reference | Endless's own tmux servers (`tmux start`), the status-line and popup integration. |
| `touch` | sessions | Putting a task in this session's scope without editing it; the session_tasks relation ladder. |
| `verb` | tasks | Verbs: the registered actions that can begin a task title. |
| `worktree` | orchestration | Per-task git worktrees: getting in, landing or pushing, abandoning, inspecting. |

### Topics

| Topic | Section | Covers |
|---|---|---|
| commit-to-main policy | orchestration | When to commit to main vs work only in a worktree. |
| committing your work | orchestration | You commit your own changes on the task branch; endless commits only its own files. |
| who am I / current session | sessions | Discovering your session id and the task it's bound to. |
| is it a decision? | decisions | Three tests (real alternative, outlives the task, the user made it); zero is normal; else a lesson. |
| preference vs prohibition | decisions | Soft signals ('ideally','usually') are not rules - verify before recording. |
| the handoff (generated, not authored) | orchestration | Spawned sessions get a rendered handoff; agents never write it. |
| worktree DB sandbox (--db main vs sandbox) | orchestration | Self-dev DB routing and the --db choice. |
| built-in worktree extensions (Go support: go.work per worktree) | orchestration | Endless's own per-worktree steps, run at creation and before every session start; the Go one writes a go.work so a main checkout's go.work never breaks the worktree. |
| shell helpers (esu / esp / esf) | orchestration | cd into your worktree and export ENDLESS_SESSION_ID. |
| blocking semantics | tasks | How unverified/unreviewed/confirmed/assumed/completed affect whether a blocker is still active. |
| verbs | tasks | The registered action words that can begin a task title. |
| research-task field model | tasks | For a research task, text = the request, outcome = the deliverable. |
| per-task verification suite | orchestration | One suite per task and the one-command verify handoff (`endless task verify`, .endless/tasks/e-*/). |
| commit message convention | orchestration | Commit subjects on a task branch take the form E-<id>: verb-first summary. |
| landing is the user's call (ask first) | orchestration | Never run worktree land or drop on your own initiative - ask every time. |
| work you discover mid-task (do it, reopen, or file it) | tasks | Four-case test for a drive-by discovery: do it now, reopen your own landed work, file it with --cleans-up, or fold symptoms into one root cause. |
| lean toward fewer tasks | tasks | Prefer one task over several - every filed task spends the user's review attention. |
{{if .report_gate}}| $FULL | tasks | The sigil licenses one response that bypasses the minimizer entirely, not a sticky mode. |
| $CUT / $BLOAT / $WRONG / $GOOD | tasks | The four labels that annotate the preceding turn and build the minimizer's eval corpus. |
{{end}}| --keep-status (edit the content, infer nothing) | tasks | Suppressing every status auto-transition that task update infers from an edit. |
| recovering a tmux window after a crash | orchestration | tmux-resurrect restores the window but not its @endless_* options; `session resume --rebind --no-sibling-panes` re-enters it instead of abandoning it. |
<!-- END generated -->

## Important notes (always relevant)

- **Don't mark items `confirmed`.** Set them to `unverified` and let your user confirm — or `assume` if you can't easily verify.
- **Don't mark research or brainstorm items `completed`.** Set them to `unreviewed` with `--outcome` and let your user read the outcome first. A self-declared finish is not the last word on work whose deliverable is information.
- **Always claim before writing code.** Even when enforcement is off, claiming registers your session and creates the worktree.
- **Use the worktree.** Don't make project changes in the `main` checkout's working tree.
- **Use `--agent` for agent-friendly output.** `task list --agent`, `task show --agent`, `task next --agent`, etc. `--format agent` is the same thing spelled long, and works the same way on every command that renders a result. (`--llm` was the old name; it now refuses with a pointer at `--agent`.)
- **Tasks have hierarchy.** Use `--parent <id>` when adding child items.
- **Verify preferences before recording prohibitions.** Soft signals ("ideally", "usually", "I'd prefer") are not rules. See `endless guide decisions`.
- **Use the literal task ID printed by `task add`.** IDs advance globally across parallel sessions — never guess.
- **`.endless/db-ledger/` is durable state, committed to git.** Don't add it to `.gitignore`.
