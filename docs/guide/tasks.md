# Tasks: Fields, CRUD, Verbs

Everything about manipulating the task tree: what each field is for, the full command surface, and the verb registry that validates titles.

---

## Task fields

Every task has one short name, one short description, and a set of long-form content slots. Each slot has one job, and putting text in the wrong one is the commonest way a task stops being readable.

| Field         | Length         | Purpose                                                                                          | How to set                                         |
|---------------|----------------|--------------------------------------------------------------------------------------------------|----------------------------------------------------|
| `title`       | ≤ 60 chars     | The task name: WHAT, recognizable rather than descriptive. Verb-first (see Verbs below). | Positional arg on `task add`; `--title` on update. |
| `description` | ≤ 256 chars, one line | WHAT the task will do, starting with the title's verb. Shown by default in `task list` / `task show`. It describes the task; it is never a spec. | `--description` (inline) / `--description-file <path>` on `task add` / `task update`. |
| `justification` | Short        | **Research and brainstorm only:** why the work cannot be inline in a do-task. Required by `--type research` unless the parent is an underway epic (see **Research-type gate**); refused on every other type. Shown with `task show --justification`, directly after the description and before context. | `--justification` (inline) on `task add` / `task update`; writing it again rewords it; `--clear justification` on `task update`. |
| `brief`       | Short to long  | **Plan, research and brainstorm tasks:** what the task asks for — the objective, the context a session needs to start, and success criteria where your user already stated them. Not a scope list and not options. **Required** to file a `plan` task, and what a plan, research or brainstorm task is started from in place of a plan. Shown with `task show --brief`, directly after the description. | `--brief` (inline) / `--brief-file <path>` on `task add` / `task update`; `--clear brief`. |
| `context`     | Long-form      | Why the task exists: how things work today, what prompted the task, and the evidence for it (logs, counts, repro). Never how the work will be done. Shown with `task show --context`, directly after the description. | `--context` (inline) / `--context-file <path>` on `task add` / `task update`. |
| `analysis`    | Long-form      | Design and investigation toward a plan: the how, rationale and rejected alternatives, scope, acceptance ideas, open design questions. Shown with `task show --analysis`. | `--analysis` (inline) / `--analysis-file <path>` on `task add` / `task update`. |
| `plan`        | Long-form      | The work to do, in two parts: its **plan items** — discrete, independently checkable one-line statements of what will be true (see [Plan items](#plan-items) below) — and the approach prose: the files and functions it touches, how. Rationale and rejected alternatives belong in `analysis`, not here. **Required before a task can be claimed or spawned,** and to file a `todo` or `bugfix` at all (at least 128 characters; see [Adding tasks](#adding-tasks)); a `todo` or `bugfix` also needs at least one deliverable item before it can be approved or spawned. Name files and functions, never line numbers — see **No time-frozen specifics** below. Shown with `task show --plan`, items first. **A plan task has no plan until its session writes one** — see `endless guide tasks/planning`. | Prose: `--plan` (inline) / `--plan-file <path>` on `task add` / `task update`. Items: `--items-file <path>` on the same commands, or `task plan add`. |
| `notes`       | Freeform       | Catch-all: history, progress, dated updates, who said what. Use sparingly. Shown with `task show --notes`. | `--notes` (inline) / `--notes-file <path>` on `task update`. |
| `outcome`     | Short to long  | The result — the deliverable. **Required** when completing a `research`/`brainstorm` task (the outcome IS the deliverable). Optional on `confirm`/`assume`. Shown with `task show --outcome`. | `--outcome` (inline) / `--outcome-file <path>` on `task confirm` / `task assume` / `task update`. |
| `reason`      | Short          | Why the task ended. **Required** on every abandonment — `declined`, `obsolete` and `superseded` alike — given with that command; one already stored does not count. Kept apart from `outcome` so abandoning findings work never overwrites the findings. Shown with `task show --reason`. | `--reason` (inline) / `--reason-file <path>` on `task update` / `task decline`; `--outcome` given *with* an abandonment status, and on `task supersede`, is stored as the reason. |

`justification`, `brief`, `context`, `analysis`, `plan`, `outcome`, `reason` and `notes` are **content**: each is one row per task in the database under that name, and the name is also the CLI flag, the `task show` heading and the mirror file (`.endless/tasks/e-NNNN/<name>.md`). `title` and `description` are columns on the task itself.

**The limits are enforced on write.** `task add` and `task update` refuse a title over 60 characters, a description over 256 characters, containing a newline, or not starting with the title's verb, and a task, decision or session id (`E-NNN`, `ED-NNN`, `ES-NNN`) in either — and the refusal names where the text belongs instead. A limit applies to the field being written: an update that does not touch an older, longer title or description is not refused, and nothing is ever truncated. Ids are fine in every content slot.

### What a title is NOT

- **Not the how.** Drop the mechanism: "via…", "by…", "using…", "proposed at X and ratified at Y".
  - before: *Replace tasks.tier with complexity and risk rating axes proposed at submit and ratified at approve*
  - after: *Replace tasks.tier with complexity and risk rating*
- **Not the why.** No "so that…", "to avoid…", "instead of…" clause.
  - before: *Close the land window where the migrated DB meets the stale installed binary*
  - after: *Close land's window between migrated DB and stale binary*
- **Not a table of contents.** No colon, dash or parenthetical followed by a list of sub-parts.
  - before: *Rework the errors surface: list vs show, project attribution, width, and remedies*
  - after: *Rework the errors surface*
  - before: *Build Endless's per-task verification-suite system: language-agnostic, triple-runnable*
  - after: *Build per-task verification-suite system*
- **Not a task or decision id.** Name the other thing in words, and put the relationship in a task link.
- **No qualifier that does not distinguish.** Keep "in hookcmd's claude-skip suite" when a sibling title would otherwise collide; drop "when run from a self-dev session" when it is detail.
  - before: *Fix worktree land writing task.landed to the sandbox DB when run from a self-dev session*
  - after: *Fix worktree land writing to sandbox DB from self-dev shell*
- **Not over 60 characters.**

### What a description is NOT

A description is the blurb on a page that lists tasks: WHAT the task will do, in at most 256 characters. **It starts with the title's verb** — enforced on write — so the first thing it says is what the task will do: under *Fix worktree land writing to sandbox DB*, "Fix worktree land so it always writes the landing to the main database…", never "Running worktree land from a self-dev shell…".

- **Not when before what.** "When X happens, do Y" becomes "Do Y when X happens".
- **Not jargon a stranger can't decode.** An internal nickname ("the pivot gate") is replaced by what the thing does ("the hooks that match topic-change phrases").

- **Not the how.** Mechanism, files, tables, flags and steps go in `analysis` (design) or `plan` (approved work).
  - before: *Replace tasks.tier with two rating axes per ED-138/ED-139: nullable FK columns to seeded complexity_levels and risk_levels tables (low=1, medium=3, high=5; 2 and 4 unseeded), Go int-const enums with String()/Parse(), agent-proposed at submit and user-ratified at approve. Ratings do not move status. Tier is removed rather than kept — …*
  - after: *Replace tasks.tier with two rating axes to be agent-proposed at submit and user-ratified at approve. The two axes will be complexity and risk and both will use rating values of 'low', 'medium' and 'high'.*
- **Not the world as it is today, the backstory, or the evidence.** How the system behaves now, the incident that prompted the task, logs, counts and repro all go in `context`.
  - before: *The errors surface has seven problems, found while reading two real incidents. 'show' lists rather than showing one item, … The default listing omits the project, so 'errors show' printed 'no errors' inside one project while the status line reported one error and one warning from another … (six more sentences)*
  - after: *Rework endless errors and its status-line notification: a real single-error show, project attribution, compact severity icons, consistent codes, remedies per error, and rename 'badge' to 'notification row'.*
- **Not why this approach.** Alternatives, tradeoffs and "rather than kept because…" go in `analysis`.
- **Not a task or decision id.** Say what the other thing is in words, and make the relationship a task link. "Informs the caps task" cannot be read without opening that task.
  - before: *… fail on main as of a01840e: … Surfaced during E-119 verification via 'go test ./...'.*
  - after: *Two tests in internal/hookcmd/claude_skip_test.go fail on main: TestShouldSkipForWorktreeAt_WorktreeBinaryMissing and TestShouldSkipForWorktreeAt_SelfIsGlobal.*
- **Not a pointer.** Never "See --analysis", "Plan attached" or "Details in the plan". Every field already renders under its own heading.
- **Not history.** Progress, "already landed", dated updates, who said what when, completion reports and lessons go in `notes` (or `outcome`/`reason` where they record the end).
- **Not two tasks.** If the WHAT needs "Separately, …", file a second task.

Ids stay fine in every other slot. Text moved out of a description keeps its ids verbatim.

### Distinctions in practice

- **Loading a field from a file.** Every long-form field has a `--<field>-file <path>` twin. It refuses an empty or whitespace-only file rather than blanking what's there — see [An empty `--<field>-file` is refused](#an-empty---field-file-is-refused) below.
- **Description vs plan.** The description says what the task is; the plan says how it will be done, and is what you'd hand to an engineer. A description is never a sufficient spec — a task cannot be claimed or spawned without a plan (see [Plans and open questions gate spawning](#plans-and-open-questions-gate-spawning)). If you're writing more than a sentence or two into `--description`, stop: it belongs in `--context`, `--analysis` or `--plan-file` (`--plan` stores its argument verbatim as inline content; pass a path to `--plan-file` to load a file).
- **Context vs analysis.** Context is the problem: what is true today and why that is worth changing. Analysis is the solution taking shape: how, and why this way. A stranger reads context to see that the WHAT is worth doing, without reading the plan.
- **Plan vs handoff.** The plan is for humans and for the spawned session, which `endless task spawn` directs it to read. The session's *opening input* (the handoff) is generated from a template at spawn time, not stored on the task; see `endless guide orchestration`.
- **Analysis vs plan.** Analysis is supporting evidence gathered *before a plan is written on a do-task* — comparisons, findings, raw material. The plan is the actionable part. A deliverable-shaped task (an audit, or a `research`-type task) puts its *result* in `outcome`, not `plan` or `analysis`; for research tasks specifically, see the Research-task field model below.
- **No time-frozen specifics.** No durable field — description, context, analysis, plan, outcome, or a decision body — may carry a byte count, a file size, a line number, a `file.ext:NNN` citation, a match count, or a sha of something that still moves. They have near-zero historical value and go stale the moment anything else lands, which leaves a later session unable to tell whether to trust them. Cite a durable identifier instead — a function, handler, command or symbol name — or better, state the SEARCH that finds the sites rather than the sites themselves. This is enforced on write, on both the inline flag and its `--<field>-file` twin, and there is no escape flag.
- **Outcome.** Single field for "how this task ended." Required where the *why* must be captured at the moment of the decision: completing a `research`/`brainstorm` task (the outcome IS the deliverable) and abandoning one — `declined`, `obsolete` and `superseded`, none of which record the reason anywhere else. Optional on `confirm`/`assume`, where "we tested it and it worked" rarely needs prose. `task decline` uses `--reason` as the CLI flag (stored as outcome internally).

### Plans and open questions gate spawning

Filing is cheap: a task may be filed with no plan, and that is legitimate — you should not plan work you are not doing, in an area you may not know. Such a task simply parks at `unplanned`.

What a task needs is a plan **before anyone starts it**. `task claim` and `task spawn` refuse a task that:

- has **no `plan`**, or
- has **any open question** (see [Open questions](#open-questions) below).

The plan requirement is **type-aware**. A `plan`, `brainstorm` or `research` task with a non-empty **`brief`** passes without a plan: a plan task's plan is what its session writes, a brainstorm draws its plan out of the requester, and research's shape is its result. Context is background and does not start any of them. An `epic` is framed by its `context` until it gets fields of its own. A `todo` or `bugfix` needs a plan whatever its brief or context says.

A `plan` task is never claimed or primed: spawning it starts the session that plans it, without claiming it, and approving its plan converts it to the do type its session then claims. See `endless guide tasks/planning`.

`task spawn --allow-open-questions` starts a task with its questions still open, listing each one; it does not excuse a missing plan. That is the user's call: an agent that meets the refusal stops and asks rather than passing the flag itself.

Status is not part of the gate: a `submitted` task with a plan and no open questions can be claimed or spawned without being moved to `ready`. One approval is, for a task with plan items: `task spawn` refuses items the user has not approved as they stand — never approved, or changed since — and names `task plan approve <id> P<n> …` (see [Plan items](#plan-items)). Approving a task with no items records that a human reviewed the plan and moves it from ⚑ approve to ▶ do on the board; it does not unlock anything. While a question is waiting on the user, those rows read ⚐ act (not yet approved) and ¿ answer (approved), so the board shows at a glance which of the two acts is still the user's; an answered or closed question no longer counts.

The refusal says how to proceed: write the plan, attach it (`task update <id> --plan-file <path>`, which moves the task to `submitted`); answer or close each open question. Or let a session do the first part: `task prime <id>` starts one that reads the task in, drafts the plan, asks its questions, and waits (see **Primed sessions** in `endless guide orchestration`). There is no grandfathering — an older task meets the gate exactly as a new one does, which is how it finds out it needs a plan.

### Binding before a claim

`task claim`'s no-plan refusal names one more route, and only claim's does: if you and your user are working out the plan together now, `endless task bind <id>`, and claim once the plan is attached. The gate is not loosened — bind is the step before a claim, not a way around it.

Bind makes your session the task's owner (`sessions.task_id`) without moving its status, creating a worktree or passing the gate. `session status` anchors on the bound task, and `task show` lists your session under **Bound**. When the plan is attached, `task claim <id>` from the same session moves the task to `underway`, creates the worktree, and upgrades the row to **Claimed**. Until then, writes stay refused: there is no worktree, and edits in the main checkout are refused as they are for any session.

Spawn's and prime's refusals do not offer bind. They hand the task to a new session, which has nobody to work the plan out with yet.

Run from a shell pane, `task bind` binds the one live Claude session in the same tmux window. With none, or with more than one, it refuses and says to run it from the Claude session that should own the task — or, with several, to name it with `ENDLESS_SESSION_ID=<id>`.

### A task is continued only from its earlier session

A task some session holds or held — running or ended — is continued in that session, whose transcript is where the reasoning is. `task claim`, `task bind`, `task spawn` and `task prime` all refuse it, change nothing, and name the most recent holder and `endless session goto <id> --resume`, which focuses the session if it is running and reopens it in a new window if it has ended. A session claiming or binding its own task again is not refused.

A Claude session started in the task's worktree is held to the same rule at SessionStart: it is not bound when another session in a different tmux pane holds the task, nor, on a fresh start, when an ended session held it. Both you and your user are told to run `endless session goto <id>` (`--resume` for an ended holder) and close the new session. A resume, `/clear` or `/compact`, or an earlier holder in the same pane, binds as before.

Starting a task over with a fresh transcript is your user's decision, never yours: `endless session goto <id> --resume --new-transcript`. Report the refusal rather than looking for a way around it.

### Plan items

A **plan item** is one line stating something that will be true when the task is done. Items are numbered per task — `P3`, or `E-NNNN.P3` from outside it — and a number is never reused or renumbered. There are two kinds:

- a **deliverable** states something the work will make true;
- an **exclusion** states something the task will not do or change ("does not change the ledger event format") — the "out of scope" list, made checkable.

Each item is discrete and independently checkable: someone who reads only the item and the finished work can say whether it holds. If the plan needs something done a particular way, the statement says so; if it does not say how, the way it is done is not a deviation. Rationale goes in `analysis`, approach in the plan prose. An item may carry a `verify` (how to tell it is true) and a short `detail`.

Write a whole set at once from a TOML file, one `[[item]]` table per item, in display order:

```toml
[[item]]
statement = "task show --plan renders the items before the prose"
verify = "tests/test_plan_items.py"

[[item]]
kind = "exclusion"
statement = "Does not change the ledger event format"
```

```bash
endless task update <id> --items-file <path>     # also on task add
endless task plan add <id> "<statement>" [--kind exclusion] [--verify "..."]
endless task plan edit <id> P3 --statement "..."
endless task plan withdraw <id> P3
endless task plan move <id> P3 1                 # display order only
endless task plan approve <id> P1 P3             # the user's: approve items as they stand
endless task plan list <id> [--all]
```

`task plan list` and `task show` lay the items out as a table — number, three glyph slots (state, origin, kind), then the statement with its `verify:` and detail wrapped as one block to the terminal's width — with this legend under it: ✓ approved  ~ changed  – withdrawn  + grown  ↷ post-land  ✗ exclusion

The file's keys are `id`, `kind` (default `deliverable`), `statement`, `verify` and `detail`, and anything else is refused. An item with an `id` names an existing item, kept and edited where it differs; one without is added; an active item the file leaves out is withdrawn. Each task's items are mirrored to `.endless/tasks/e-NNNN/items.toml` in this same format — copy it, edit the copy, and load it back.

**Approval is of the items, one at a time by default.** The user approves each item as it stands with `task plan approve <id> P1 P3` — naming a withdrawn item accepts its withdrawal. `task approve` then approves the task, and only once every item is approved; `task approve <id> --include-plan-items` approves every item not yet approved and the task in one call, for a user who has read the whole plan. The same holds for `task update --status ready`. Approving items, like approving the task, is the user's act: an agent never runs either itself. `task approve` also refuses a `todo` or `bugfix` with no active deliverable item (or any task whose only active items are exclusions); so does `task spawn` (a `ready` task with a prose-only plan included), which also refuses items not approved as they stand, and names the `task plan approve` call that clears it — spawn needs the items approved, not the task. `task claim` is not gated: a claiming session can write the items itself. On a `ready` task, a change to the item set — an item added, withdrawn, or with a changed statement or kind — sends it back to `submitted`; an edit to the plan prose no longer does. An item added to a task that has never had items is planned, not grown.

**While `underway`**, a new item is a **grown** item: work beyond the approved plan. Approved items can still be edited or withdrawn, but every such change keeps the task from reaching `unverified` until the user re-approves — `task approve` on an underway task moves the baseline to the items as they are, which is how a redesign is accepted, in one place. From `unverified` on, items are frozen; `revisit` unfreezes them.

**"Plan drafted, N questions open" is a complete, filed state, not a failure.** When you plan a task and hit questions only your user can answer, do not decide them to make the plan look finished. Attach the plan you have, ask the questions with `endless question ask <id> "…"`, and stop. The task is parked until they are answered, `task show` says so prominently, and the questions are recorded durably instead of scrolling away in chat. Filing is the way to ask, not the opposite of asking. A question you can put to a live user in the conversation, ask there instead: rows are for when nobody is there to answer.

---

## Viewing tasks

```bash
# List tasks for the current project
endless task list                                    # flat, sorted by ID
endless task list --all                              # include done items
endless task list --status ready                     # filter
endless task list --status unplanned,ready          # comma-separated
endless task list --phase now
endless task list --parent E-101
endless task list --parent none                      # roots only
endless task list --related-to <id> --rel-type blocks
endless task list --sort status                      # id, status, phase, complexity, risk, created, title
endless task list --complexity low --risk low        # filter by rating
endless task list --complexity none                  # unrated only
endless task list --agent                            # token-efficient agent output
endless task list --json
endless task list --format agent                     # the long form of --agent

# Detail for one task
endless task show <id>
endless task show <id> --all-fields
endless task show <id> --plan
endless task show <id> --analysis
endless task show <id> --children
endless task show <id> --outcome
endless task show <id> --no-description
endless task show <id> --brief                       # previews, not bodies (256 chars)
endless task show <id> --brief=40                    # ...cut to 40 instead
endless task show <id> --agent
endless task show <id> --json                        # every body, no flag needed

# Has the work landed?
endless task landed                                  # tasks with a landing on record
endless task landed <id>                             # one task's landing history
endless task unlanded                                # finished tasks whose work has not

# Top actionable tasks, ranked
endless task next
endless task next --limit 5
endless task next --all                              # across all projects
endless task next --complexity low --risk low
endless task next --phase now
endless task next --agent

# Other reads
endless task id                                      # the task THIS session is on
endless task recent                                  # recently updated
endless task active                                  # underway + unverified + unlanded + unreviewed
endless task search "query"                          # ID, title, description
endless task search "query" --plan                   # also search the plan field
endless task handoff <id>                            # render the spawn handoff
```

Reach for `--agent` whenever you're parsing output yourself — it's token-efficient.

`--agent` and `--json` each have a long form: `--format agent`, `--format json`,
and `--format text` for the human rendering. One spelling that works on every
command that renders a result, so there is no per-command subset to remember.
Commands that have no agent rendering yet accept `--format text|json` and refuse
`--format agent` by name rather than quietly handing back the human view.
Naming two different renderings at once (`--json --agent`) is refused, not
silently resolved.

`--llm` was the old name for `--agent`. It is still recognised and no longer
works: it refuses with a pointer at the new spelling.

`--json` carries every field's body with no flag passed. The display flags
(`--all-fields`, `--analysis`, `--plan`, `--outcome`, `--no-description`) shape
the terminal render only; they do not change the JSON. In it, `null` means one
thing — the field is empty — and `<field>_chars` is always an integer, `0` when
it is, so `<field>_chars == 0` and `<field> is null` are the same question.
Children are always counted (`children_count`, `children_by_type`); the child
list itself still needs `--children`.

`--brief[=N]` is the light payload: it cuts every long field to a preview
ending in `…` rather than omitting it, so a populated field stays a string and
its `_chars` still reports the true stored length. It means the same thing in
all three formats and wins over the display flags — `--all-fields --brief`
gives previews.

### A status says what was decided, never where the code is

A task status answers *what did we decide about this work* — verified, believed
done, declined. It does **not** answer *is the code on the base branch*. Reading
it that way costs real work: a task sitting at `assumed` with its fix on a branch
nobody landed looks finished from every listing, so the bug it fixed gets found
and fixed a second time weeks later.

So `task show` states landedness rather than implying it. For a finished task —
`confirmed`, `assumed`, `completed` — the `Landed:` line is **always** rendered,
in one of four forms:

```
Landed:     2026-08-30 10:16 pm  421726c     a landing is on record
Landed:     never                            nothing on record, nothing outstanding
Landed:     never — 3 unlanded commits       the branch still holds the work
Landed:     unknown — base branch unresolved the probe could not run
```

`never` is the value in both negative cases; the clause after the dash qualifies
it. `unknown` is a third value and never collapses into `never`: a probe that
could not run has not established anything.

Two commands answer the two follow-up questions, and they are easy to confuse:

- `endless task unlanded` — which finished TASKS claim to be done while their
  work has not reached the base branch. Two sections: work to land, and tasks
  with no landing on file at all.
- `endless task unsettled` — whether a WORKTREE is modified (commit or discard)
  or unlanded (land). See [orchestration](orchestration.md#why-a-worktree-is-unsettled-task-unsettled).

Landedness is measured by CONTENT, never by SHA: `worktree land` rebases, so a
landed commit keeps a different hash on the branch forever. Commits confined to
`.endless/` do not count as the task's work — they are Endless's own records.

### Every listing stops at 20 rows and says so

Every listing surface in Endless renders at most 20 rows — the task tree
(`task list`, `task search`, `task next`, `task recent`, `task landed`,
`task unsettled`, `epic list`, `decision list`), the sessions
(`session list`, `session search`, `session history`), the
registries (`project list`, `worktree list`, `verb list`) and the
raw hatch (`endless sql`). When there are more, the last line says how many were
left out and how to see them:

```
… 1340 more rows (--no-limit)
```

- `--limit N` picks a different cap; `--no-limit` removes it. The two together
  are refused, and `--limit 0` is refused with a pointer to `--no-limit`.
- The count under a table (`35 match(es)`, `35 item(s)`) is the size of the
  **result**, not the height of the table. Those two numbers differing is the
  cap, working.
- **Do not pipe a listing to `head`.** That is what the cap replaces: `head` is
  silent, so a truncated result is indistinguishable from a complete one — which
  is how two searches once returned false "no existing task" answers.
- `--json` and `--tsv` are **uncapped**, because a program parsing them has no
  footer to read. An explicit `--limit` still caps them, and then the footer goes
  to stderr so the payload stays parseable.
- The footer prints where the missing rows *would be*. `session history` shows
  the newest messages oldest-first, so its footer is above the first line, not
  below the last; under `--sort asc` it moves to the bottom.

The one uncapped listing is `jobs list`: it renders inside the Go binary from a
compile-time registry, so it cannot grow with use.

`endless task id` is the one read that takes no id: it prints the task **your
own session** is on, as a single bare `E-NNNN` line, so a shell, a recipe or an
agent can compose it instead of asking you to retype an id you already claimed:

```bash
endless task show "$(endless task id)"
endless task update "$(endless task id)" --status unverified
```

It exits 1 with the reason on stderr when the session holds no task, so
`endless task id || ...` scripts cleanly. The binding is the one the tmux status
row reads — keyed by the pane the session runs in, so outside tmux there is
nothing to resolve. `endless tmux task` is an alias for it.

### Session provenance: who filed this, and who else worked it

`task show` traces a task back to the sessions that shaped it, so a task doubles as a navigational hub for jumping between them:

- The **`Created:`** line names the session that filed the task and the task that session was active on — `Created:  2026-08-04 4:38 am by ES-101 (E-102)`. Absent when the task was filed outside any session.
- The **`Sessions:`** block is the session-side peer of `This task:`, one row per session that ever touched the task, **most recent touch first**:

  ```
  Sessions:
  - Claimed:     ES-101 (E-102) [ended] tmux:unbound
  - Revisited:   ES-102 (E-103) [working] tmux:dead
  - Filed:       ES-103 (E-104) [idle] tmux:live %414
  ```

  The leading relation says how the task entered that session's scope — **Claimed** (the session claimed it), **Bound** (the session owns it but has not claimed it — see [Binding before a claim](#binding-before-a-claim)), **Spawned** (spawned a session to work it), **Touched** (put in scope with `touch`), **Filed** (created it), **Revisited** (edited it without claiming), or **Unclassified** for a historical row recorded before the vocabulary existed. The parenthesized id is the task that session is bound to *now*; `[state]` is the session's state, or `gone` when the session row itself no longer exists.

  `tmux:` is whether anything is actually running there, observed at read time: **live** (its pane was seen, and the pane follows), **dead** (its tmux server was reached and the pane was not there, or that server is provably gone because its recorded socket now answers as a different server or refuses connections — even when `[state]` still says `working`), **unknown** (its server could not be reached, so no opinion — including a session bound before servers' sockets were recorded, whose server has since gone), or **unbound** (no pane binding at all). The raw state, not a yes/no, because only `dead` frees anything: the claim guard and the status monitor both count `unknown` as present.

  **Claimed** and **Bound** are read off `sessions.task_id`, the write-once ownership record, not off the touch — so a session that owns the task reads as its owner whatever its touch row says, and a session that owns the task without ever recording a touch is listed too. That is the same column `task spawn` refuses on, so this block and that refusal cannot disagree.

Sessions render as **`ES-NNNN`** and tasks as `E-NNNN` — separate id spaces that would otherwise be indistinguishable side by side. Feed an `ES-NNNN` straight to `endless session goto ES-101` to jump there. `--json` reports the same facts as `created_by` / `touched_by`; `--agent` as `created_by=` / `touched_by=` lines.

**`endless task sessions <id>`** answers "which session holds this, and is anything running there" on its own: one row per session holding the task, with its relation, state, `tmux` liveness, the pane when live, and whether the task is the session's **own** (its claim) or only its **focus** (where its conversation is now). Ended sessions are left out — `--all` includes them — and a task nobody holds says so. Its rows and `task show`'s come from the same read, so the two always agree. `--json` and `--agent` as usual.

---

## Adding tasks

```bash
# Work nobody has planned yet: a plan task (ask your user --spawn or --no-spawn)
endless task add "Title here" --type plan --description "..." --brief "..." --spawn
endless task add "Title here" --type plan --brief "..." --no-spawn --parent <parent_id>
# A todo or bugfix whose plan you already hold, rated in the same call
endless task add "Title here" --plan-file <path> --complexity low --risk medium
endless task add "Title here" --type bugfix --plan-file <path> --complexity low --risk low
endless task add "Title here" --type research --brief "..." --justification "..."
endless task add "Title here" --type plan --brief "..." --no-spawn \
    --blocked-by E-100                               # also: --blocks, --relates-to,
                                                     # --precedes, --preceded-by,
                                                     # --conflicts-with,
                                                     # --implements, --cleans-up,
                                                     # --cleaned-up-by, --duplicates,
                                                     # --supersedes (all repeatable)
```

**A `todo` or `bugfix` is filed with a plan.** `task add` refuses one with no plan prose or with fewer than 128 characters of it — a bare `task add "Title"` included, since the type defaults to `todo` — and the refusal points to `--type plan --brief`. Only a plan task gets a session that plans it with your user, so a do-task filed without a plan has no route to one. `task update` holds the same line: retyping a task to `todo` or `bugfix` needs a plan (stored, or given in the same call), and a plan written to one must be at least 128 characters. Clearing a plan stays allowed. Research, brainstorm and epic tasks are not affected.

`--duplicates` and `--supersedes` are also on **`task update`** — the only relation
flags there, so an existing task can be marked without reaching for `task link`:

```bash
endless task update E-101 --duplicates E-102         # applies to every id named
endless task update E-9 --supersedes E-5             # relation only — see below
```

Both record the relation and **nothing else**. `endless task supersede <old> --by
<new>` remains the surface that also closes the superseded task (and knows to hold
a reported status); `--supersedes` deliberately does not, so it never closes
something you only meant to link.

To record a decision prompted by a task, use `endless decision add "..." --about <id>` — but only if it passes the three tests in **Is it a decision?** in `endless guide decisions` (real alternative, outlives the task, the user made it); zero is normal. (There is no `--decision` flag on `task add` or `task update`.)

Use the task ID printed by `task add` **literally**. IDs advance globally across parallel sessions — never guess.

### Work you discover mid-task (`--cleans-up`)

**Filing is one of five answers, not the default — and it is never yours alone.** When you spot a bug, a rough edge, or an obvious cleanup while working a task, run these tests in order — the handoff every spawned session receives carries the same five:

**1. Could it reasonably be done now?** Then do it: note it in the commit message, and add it to the task as a grown plan item. It is reported through the reconciliation (see [Reconciling before a verify](#reconciling-before-a-verify)), where your user meets it as a `more` question before any verify — not after the fact in your reply:

```bash
# The task row is what posterity reads; the commit is transient.
endless task plan add <id> "<what is now also true>"
```

On a `research` or `epic` task, which is not reconciled, record it in the plan prose instead: `endless task update <id> --plan-file <path> --keep-status`, and say so in your reply.

**The test is cost and reviewer confusion, not kinship.** How big is the fix, and would carrying it in this diff mislead whoever reviews it? "Not a pure example of this task" is not a reason to file — a one-line fix in a file you already have open is cheaper to make than the task row describing it. Do not let purity get in the way of proficiency.

The bound this test really protects is **size**, not relatedness: a *large or risky* drive-by stays a separate task, because fixing it inline inflates the diff your user reviews, couples two unrelated changes into one land, hides the change the task was actually about, and expands the blast radius of a revert. A small unrelated fix does none of that.

Recording the grown scope is not optional. The commit message is found only by someone already reading that diff, and your reply dies with the session; the task row is what anyone reads later. A task whose plan describes only its original scope is a lie about what shipped under it.

**2. Is it a bug in work THIS session landed?** Then reopen the task that shipped it — `endless task update E-<id> --status revisit` — and fix it there. A defect in your own landed work is that task done wrong, not a new task. See [Fix a bug in your own landed work](orchestration.md#fix-a-bug-in-your-own-landed-work).

**3. Otherwise, ask your user before filing.** You have the context to explain a finding; you do not have the standing to rule on whether it earns a row. Filing reflexively inflates the backlog your user has to review, prioritize and schedule; dropping it silently loses a real finding. So put the decision in front of them, in this shape:

- **What you observed**, and why it would matter to someone who was not in this session. Enough to understand the purpose and no more — not a repro transcript, not a diff, not a plan.
- **The case for filing:** what goes unfixed or unremembered if it is dropped, who trips over it next, whether it compounds.
- **The case against:** the review and scheduling cost, whether an existing task already covers the area, whether it is a symptom of something already filed, whether noticing it again later costs less than carrying the row.
- **Your recommendation**, so your user is ratifying a judgement rather than doing the triage themselves.

They answer; you file or drop on that answer.

**4. Filing on that answer** — a plan task linked back to the one you're on, so a session of its own plans it with your user. Ask your user whether to spawn that session now (`--spawn`) or leave it to start later with `task spawn` (`--no-spawn`); one of the two is required:

```bash
endless task add "Verb-first title" --type plan --cleans-up <current_id> \
    --description "What it will do" --brief "What you saw and why it matters" --spawn|--no-spawn
```

If your user wants it done as a `todo` or `bugfix` straight away and you hold its plan, file it with `--plan-file` and ratings instead, and confirm with them before implementing it.

`cleans_up` is the canonical follow-up link (see [When to use each relation type](#when-to-use-each-relation-type)), so the discovery stays attached to the work that surfaced it and shows up as a follow-up on the parent task's `task show`.

**5. Filing more than one?** Check whether they share a root cause — file the cause, not each symptom. Two tasks that trace to one defect are one task; see [Lean toward FEWER tasks](#lean-toward-fewer-tasks) for why.

One case overrides test 1's bound: **a failure in a check you are obliged to run and report** — a red test, a lint error, a broken build in the project-wide regression you run before handing off. You cannot report that suite green while leaving it red, so fix the minimum that clears it even when the cause is otherwise out of scope, and say so explicitly in your report so the user isn't surprised by it in the diff. The override is about the obligation to report, not about being blocked: an unrelated red test rarely stops you finishing the task, and it is still yours to clear.

### Lean toward FEWER tasks

When you file discovered work, prefer **one** task over several whenever one is reasonable.

Every task you file spends your user's attention — review, prioritization, scheduling — which is the scarce resource Endless exists to protect. Several near-identical tasks cost several times the attention of one task covering the same ground, while delivering the same result. A backlog inflated with split hairs makes Endless *cost* time instead of saving it.

Split into separate tasks only when the items genuinely need **different reviewers, different decisions, or different land timing**. The rule of thumb: same file + same kind of edit + same reviewer = **one** task.

Four near-identical "document X in the guide" tasks are the anti-pattern; folding them into one task with four sub-points is the pattern. The same logic applies to any set of edits a single reviewer would approve in a single pass.

### Plan tasks (`--type plan`)

When a task should be planned by a session of its own — in the task's own project, with your user — rather than by whoever files it, file it as a `plan` task with only a brief:

```bash
endless task add "<title>" --type plan --description "<what>" --brief "<the brief>" \
    [--context ...] [--analysis ...] [--becomes todo|bugfix] --spawn|--no-spawn
```

Exactly one of `--spawn` or `--no-spawn` is required: **ask your user** whether its planning session should start now. `--spawn` starts it without taking focus; `--no-spawn` parks it until `endless task spawn <id>`. That session puts its open questions to your user, attaches the plan and items with a proposed `--becomes` type, and `task approve` converts the task to the ratified type and sends the session that type's handoff. Research and brainstorm tasks are never plan tasks. The full workflow and the rules for planning: `endless guide tasks/planning`.

### Research-type gate

`--type research` discourages casual use: a research task is justified only when its findings can't be inlined as a do-task. The CLI enforces this:

- **Exempt:** `--parent <id>` where `<id>` is an `--type epic --status underway` task. No `--justification` required.
- **Otherwise:** `--justification "<reason>"` is required and stored as the task's `justification` content.

```bash
# Exempt: parent is an underway epic
endless task add "Compare X vs Y" --type research --parent E-100

# Standalone: justification required
endless task add "Compare X vs Y" --type research \
    --justification "Needs benchmarks across 3 datasets before plan."
```

The same gate fires on `endless task update --type research <id>` (promoting an existing task to research). There a justification the task already stores satisfies it — a task retyped away from research and back need not restate why — unless the same call clears it. `--justification` again rewords it in place; `--clear justification` removes it. `--justification` is refused on any type but research and brainstorm.

### Research-task field model

A research task's deliverable is *information*, not code — so its body fields carry different roles than a do-task's. Same fields, different jobs:

| Field     | On a research task holds…                                                                                      |
|-----------|--------------------------------------------------------------------------------------------------------------|
| `brief`   | The research **request** — what is to be found out and why, and the deliverable where it was stated. Written up front, and enough to start the task. |
| `plan`    | Optional: scope, the open questions to answer, the inputs to draw on — when the requester has worked them out. |
| `outcome` | The **deliverable** — the findings and decisions, plus pointers to the implementation work the research spawns (typically follow-up tasks). Set this at completion; research's only terminal status is `completed`. |

Keep large standalone deliverables — a full research report or decision document — as a file alongside the task (today, `docs/research-<date>-<slug>.md` or `docs/decision-<date>-<slug>.md`) and reference it from `outcome` rather than pasting the whole thing inline. The `outcome` then captures the conclusions and links to the report for the detail.

> This file-alongside convention is interim and expected to evolve toward per-task directories and typed content storage; the field roles above (`plan` = request, `outcome` = deliverable) are the stable part.

### Brainstorm tasks (`--type brainstorm`)

A `brainstorm` task is the requester-led sibling of `research`. They produce the same *shape* of artifact — information, not code — but run on opposite information flow:

- **`research`** — information flows *inward*: the agent goes to external sources, gathers evidence, and synthesizes it out to the requester. Agent-led.
- **`brainstorm`** — information flows *outward from the requester*: their head is the primary source. The agent interviews, challenges, reflects, and captures. Requester-led, interview-mode.

**The behavioral contract — a session working a brainstorm task must:**

> Open by interviewing the requester. Ask questions first. Do **not** research autonomously or jump to a plan. Surface tensions, offer options, challenge the thinking, and capture ideas as they emerge. Conclude with a synthesis in `outcome` and spawn the follow-up tasks/decisions it produced. Decisions only if they pass all three tests — real alternative, outlives the task, the user made it (`endless guide decisions`); zero is normal.

Field model (mirrors the research model):

| Field     | On a brainstorm task holds…                                                                                   |
|-----------|--------------------------------------------------------------------------------------------------------------|
| `brief`   | The **seed / framing** — the spark, written up front: "I want to explore X; here's what's nagging me." A starting point, not a script, and enough to start the task. |
| `outcome` | The **synthesis** of what was landed on, plus `cleans_up` / `implements` links to the decision / research / do-tasks it spawned. Set at completion; a brainstorm's only terminal status is `completed` (with `--outcome`). |

**Ungated.** Unlike `research`, `brainstorm` requires no `--justification` — frictionless ideation is the point. A brainstorm is typically a *precursor* that resolves into new tasks linked from its outcome, and sometimes an `endless decision add` — only for a candidate that passes the three tests in `endless guide decisions`. Because the type itself signals an information deliverable, `completed` does not require an investigation-category title verb (the same exemption epics get).

{{if .releases}}### Release tasks (`--type release`)

This project releases (its `.endless/config.json` says `"releases": "on"`). A release is a task of type `release`, and the work that goes out in it links to it with `ships_in`. Grouping work this way avoids several releases in a row that could have been one.

- **The release waits for its work.** `ships_in` gates the release exactly as `blocked_by` gates a dependent, so a release cannot be claimed, spawned or landed until every task that ships in it is finished.
- **It finishes like a todo**, through `unverified`, but needs no verify suite: what it ships was verified by the tasks that ship in it. Its title names what it ships ("Next release"), so it is exempt from the lead-verb rule.
- **New work joins automatically.** A `todo` or `bugfix` filed at `now` or `urgent` — or later moved there with `task update --phase` — joins the open release. With none open, `task add` creates a root release titled "Next release" in phase `now`. With several open, it refuses and names them. The output always says which release the task joined, or that it created one.
- **`--release E-NNNN`** (on `task add` and `task update`) names the release; it must be an open release task in this project.
- **`--no-release`** records that the task changes nothing that ships. It never joins, including when it is promoted to `now` later.
- **What never joins:** `research`, `brainstorm`, `epic` and `release` tasks (an epic's children join, not the epic), and anything filed at `next`, `later` or `maybe` until it is promoted.
- **A claimed release is frozen.** Once a release is `underway` or later, nothing joins it automatically; new work goes to the next release, created if need be. An `underway` release records an exclusion plan item `Excludes E-NNNN` for each task that skipped it. Withdraw that item (`endless task plan withdraw <release> <P-label>`) to ship the task in the frozen release after all: its `ships_in` link moves there, and a release auto-join created that the move leaves empty is removed. A release already at `unverified` or later has frozen plan items, so it records no exclusion, and `task add` says so. Either way, the frozen release's live session, if it has one, is sent a message naming the skipped task and how to include it.

A contributing task does not prepare or run the release: the release task does.

{{end}}---

## Updating tasks

```bash
endless task update <id> --title "New title"
endless task update <id> --description "..."
endless task update <id> --plan-file /path/to/plan.md
endless task update <id> --items-file /path/to/items.toml   # the plan items
endless task update <id> --status ready
endless task update <id> --phase later
endless task update <id> --complexity medium --risk high   # none clears either
endless task update <id> --parent 444                # move under different parent
endless task update <id> --parent 0                  # make it a root
endless task update <id> --outcome "What was done"
endless task update <id> <id2> ... --status ready    # bulk update
endless task update <id> --plan-file <path> --keep-status   # edit, infer nothing
endless task update <id> --clear analysis            # empty a field, on purpose
```

Attaching a non-empty plan (`--plan`) to an `unplanned` task moves it to `submitted` (spec-complete, not yet reviewed — **not** `ready`, which means a human reviewed the plan; either can be spawned). Applies on both `task add` and `task update`. An explicit `--status` in the same call always wins. `task submit <id>` reaches `submitted` explicitly — for a plan attached with `--keep-status`, or a `revisit` task being re-submitted — and refuses a task with no plan. A human may then run `task approve <id>` to promote `submitted → ready`, recording the review; it is not required to spawn.

**A description edit never changes status.** The description describes the task; the plan is the spec.

### `--keep-status`: edit the content, infer nothing

`task update` reads a status change out of what you edited, in two places:

| The edit | Infers |
|---|---|
| non-empty `--plan` on an `unplanned` task | → `submitted` (plan attached = spec-complete) |
| a change to the plan items of a `ready` task (`--items-file`) | → `submitted` (what was approved changed; it needs approving again) |

A rating edit infers nothing: `--complexity`/`--risk` never move status. (The
retired `--tier 1` used to advance a pre-work task to `ready`; see
[Ratings](#ratings-complexity-and-risk).)

**`--keep-status` suppresses both.** The status you see is the status you keep. Reach for it when the edit is not a re-spec — a typo fix, a formatting pass, appending a finding to a plan that is deliberately parked at an unapproved status. Without it, a one-line append to an `unplanned` task's plan silently promotes it to `submitted`.

`--keep-status` cannot be combined with `--status`; the call is refused rather than silently resolved. Naming a status is already the explicit way to say what the status should be, and it wins over both inferences on its own.

**Editing a done task's plan changes nothing but the plan.** There was a fourth inference: a real `--plan` change on a `confirmed`/`assumed`/`completed` task flipped it to `revisit`, reading the edit as unshipped scope. Recording what shipped is now an obligation (test 1 above), so that edit is routine and benign — and the flip cost a verification `revisit` cannot walk back. Reopening is still spelled `--status revisit`, and it is your user's call, not an inference.

### An empty `--<field>-file` is refused

`--description-file`, `--context-file`, `--plan-file`, `--analysis-file` and `--outcome-file` write whatever the file holds. When the file comes back empty — a failed extraction, a `sed` that matched nothing — that used to replace the existing content with nothing and print a normal success line. It happened to a 3.5KB analysis, and the content survived only because the session still had it in context.

**Zero bytes is never a legitimate value for these fields**, so an empty *or whitespace-only* file is refused. The error names the path, so you can find the step that produced it:

```
Error: --analysis-file loaded no content from /tmp/extract.md (0 bytes).
  Refusing to blank analysis: an empty file is far more often a failed
  extraction than an intent to erase the field. Re-check the command
  that produced the file.
  To erase analysis on purpose, say so: --clear analysis
```

The refusal is unconditional. **There is no `--force`** — that is the whole design, not an omission. `--force` is exactly the flag a mistaken caller appends after reading a refusal, which would restore the failure mode with an audit trail claiming it was deliberate.

Emptying a field is a separate, explicit act:

```bash
endless task update <id> --clear analysis                  # repeatable
endless task update <id> --clear description --clear plan
```

`--clear` names the field it erases, so it cannot be produced by a pipeline that went wrong, and it is refused alongside that same field's `--<field>` / `--<field>-file` — two flags writing one column is the ambiguity the guard exists to remove. It is available on `task update`, `epic update` and `decision update`; not on `task add` or the status-transition verbs, where there is nothing yet to clear. The inline `--<field> ''` form still clears too, for the same reason `--clear` is safe: it names the field.

---

## Status transitions

```bash
endless task submit <id> --complexity low --risk low # agent: unplanned/revisit → submitted, proposing both ratings
endless task approve <id>                            # human: submitted → ready, ratifying both ratings
endless task approve <id> --risk medium              # ...overriding (or supplying) a rating as you ratify
endless task claim <id>                              # ready → underway + create worktree
endless task update <id> --status revisit            # hand the task back (see `task release`: disabled)
endless task reconcile <id> [--file <path>]          # todo/bugfix: reconcile the work against the plan items first
endless task update <id> --status unverified             # work done, reconciled and settled, awaiting verification
endless task update <id> --status unreviewed --outcome "..."   # research/brainstorm: outcome written, awaiting the user's read
endless task confirm <id> --outcome "..."            # user-only — sessions do not self-confirm
endless task assume <id> --outcome "..."             # believed complete, can't verify
endless task decline <id> --reason "..."             # active decision not to do
endless task update <id> --status obsolete --reason "..."    # no longer needed, nothing replaced it
endless task supersede <id> --by <new_id> --outcome "..."    # supersede with another task
```

### Reconciling before a verify

A task with plan items — every `todo` and `bugfix` must have them — can be set to `unverified` only after a **reconciliation**: the agent's record, made after implementing, of how the work compares with every active plan item. A different route usually feels like ordinary engineering while you are on it and only looks like a deviation when the diff is read against the plan, which is why this happens after the work, before anyone is asked to verify it.

`endless task reconcile <id>` shows every item, its earlier verdict and answer, what changed since the last reconciliation, and a file to fill in: one `[[entry]]` per active item, with a **verdict** and a note.

| Item kind | Verdicts |
|---|---|
| deliverable | `as_planned`, `differently`, `not_done`, `blocked`, `deferred` (post-land items only) |
| exclusion | `kept`, `not_kept` (the work did what it rules out) |

**Work that can only happen after the land** — it needs the landed, migrated, installed result and produces no code — is a **post-land item**: marked on the item, reconciled `deferred`, landed to the `landed` status, and settled by a post-land reconcile on the landed task. The rules, including reopening the landed task when the post-land work needs code: `endless guide tasks/post-land`.

`endless task reconcile <id> --file <path>` records it. Every **discrepancy** — any verdict other than `as_planned`, `kept` or `deferred`, and any grown item the user has not approved — is filed as an open question tagged with its **kind**, ranked most to least concerning: `excluded`, `less` (not done), `blocked`, `different`, `more` (grown). `question list` sorts by that rank. "No discrepancies" is recorded affirmatively, by giving every item a verdict; it is never inferred from silence.

If it files questions, put them to your user **one at a time**, in the order it prints them: what differs from the plan and why, the options with their pros and cons and your recommendation, then stop, so they can ask about it before answering. Record each answer with `endless question answer EQ-<n> "<answer>" --by user` before presenting the next. `endless question list <id>` shows them all at once, in the same order, for a user who wants the whole list. When all are answered, make any changes and reconcile again. An item whose earlier question was answered and whose verdict is unchanged needs `answer_holds = true` with a one-line reason, or `reask = true` with what changed: judge the earlier answer against the whole task as it is now, not the item alone — a redesign can make an answer wrong that was right before. A changed verdict always files a new question. Re-approving after a redesign closes, as moot, the open questions on withdrawn items.

**The gate.** Setting `unverified`, or `assumed`, refuses a task with plan items, and any `todo` or `bugfix`, unless all of these hold, and `task verify` checks them again as a backstop:

- the task has at least one active deliverable item;
- the items match what the user approved (re-approve with `task approve` after a change);
- every active planned item is approved, including items first added while the task was `underway` (approve with `task plan approve`). Approval cannot be given later, because items freeze from `unverified` on. A grown item needs no approval of its own: the answer to its reconciliation question settles it. `task verify` skips this one, and so does a move from a status where the items are already frozen, so tasks that reached `unverified` before this rule are not stranded;
- the latest reconciliation is current: no code outside `.endless/` changed on the branch since (a clean `git rebase` does not count; an edit does), and no item changed since;
- every active item has exactly one entry, and every discrepancy's question is settled — answered or closed, by anyone — or carries a kept earlier answer.

A `todo` or `bugfix` cannot be created at `unverified` or any later status that reports its work, since nothing could have been reconciled yet. `worktree land`'s own move to `assumed` is not gated: the verify it requires already was. A task with no items at all is let through by `task verify` only, because it reached `unverified` before itemized plans existed.

Found a bug in work you already landed? Reopen that task (`--status revisit`) instead of filing a new one — see [Fix a bug in your own landed work](orchestration.md#fix-a-bug-in-your-own-landed-work).

### Superseded work is `superseded`, never `obsolete`

**When something replaced the work, the record is the relation — not
`obsolete`.** The axis is *whether anything took over*, not whether the work
shipped. `obsolete` means **no longer needed, and nothing replaced it**; that is
the same line Endless draws for decisions, where `decision supersede --by` names
a successor and `decision obsolete --reason` says it "stopped applying and
nothing replaced it". Reaching for `obsolete` when there IS a successor throws
away the one fact worth keeping.

That fact is a relation **and** its own terminal — one command writes both:

```bash
endless task supersede <old> --by <new> --outcome "..."   # superseded_by recorded; status → superseded
```

`superseded` is refused unless the relation is actually there, which is the
mirror of the rule above: the status names a successor, so it needs one to name.
Set by hand on a task nothing replaced, it would send every reader looking for a
task that does not exist. Decisions have enforced the same shape for as long as
they have had the status — `decision supersede` requires `--by`.

`task supersede` keeps a reported task's status exactly as it stands (an unreported
one becomes `superseded`) and records `superseded_by`. Holding the reported
status is about not overwriting which terminal the work actually reached — the
supersession rides on the relation either way. A **terminal**
status then shows the supersession alongside it — `assumed (superseded by E-101)`
on `task show`'s `Status:` line, appended to the row in `session status`, and as
a `superseded_by` key in the `--agent` and `--json` modes of both. So a superseded
task reads as *handed on*, not *abandoned*, without anyone having to go looking
for its relations.

The human **tables** are the exception: `task list`, `task recent`,
`task search`, `task next`, `task active` and `task show --children` render the
bare status. They share one Status column across every row, so annotating a
handful of cells sized the column for all of them and took the difference out of
every title — a real cost for a fact one `task show` away.

**Every abandonment requires a reason.** A task can be abandoned three ways — `declined`, `obsolete`, `superseded` — and all three are
refused without a reason: `--reason`, or `--outcome` given with the status,
which is stored as the reason. It must come with the command that closes the
task: a reason already stored does not satisfy it. The requirement is on the STATUS, not on a verb, so it holds whichever
route you take: `task update`, `epic update`, `task decline`, `task supersede`.

`superseded` is included even though it already needs a `superseded_by` relation.
The relation records WHAT took the work over; it does not record WHY it was
handed on, and a later reader needs both. Exempting it would have left the
plainest form of the commonest abandonment — `task supersede <old> --by <new>` —
recording no reason at all.

The one exemption is structural rather than a carve-out: `task supersede` on work
that was ALREADY REPORTED keeps the status it earned, was never abandoned, and so
reaches none of the three statuses.

Rows written before this guard are left as they are — a reason invented after
the fact would read as authoritative and be fiction.

**Shipped work CAN be `obsolete`.** Code that is being *deleted* rather than
superseded is obsolete in the plainest sense of the word: no longer in use.
There is no successor to name, so
`task supersede` has no answer for it, and `declined` — an active decision not to
*do* the work — says something false about work that was built and landed. The
fact that it shipped is not lost by saying so: that lives in the landing record,
which is where `task show`'s `Landed:` line comes from.

### Ratings: complexity and risk

Every task carries two independent ratings, each `low`, `medium` or `high`, or
unrated:

- **complexity** — how much human-AI interaction is still needed to nail down
  the specifics.
- **risk** — the blast radius if the work is wrong.

They are separate on purpose: a one-line change can still be high risk, and one
scalar would hide that.

**The agent proposes, the user ratifies.** `task submit` is refused until both
are set — pass `--complexity`/`--risk` on the call, or set them earlier with
`task add`/`task update`. `task approve` is refused while either is unrated, and
accepts the same two flags to supply or override one; it reports the ratings it
ratified. `task update --status submitted` and `--status ready` meet the same
gates, since they are the same acts under another verb.

Attaching a plan promotes a task to `submitted` too, so an **agent** attaching
one must rate it in the same call. `task add --plan` by an agent with either
rating unset files nothing and names the missing flags; `task update --plan`
writes the plan, keeps the task at its status, and names `task submit <id>
--complexity … --risk …` as the way on. Ratings already on the task count.
Epics are exempt — their status is derived from their children.

A **person** attaching a plan is never refused: the user ratifies ratings and
should not have to originate them. The `rater` background job proposes them
instead — every few minutes it rates `submitted` tasks with either rating unset,
writing only the unset axes and only while the task is still `submitted`, so a
rating anyone gave always wins. `endless rater run --task <id>` runs it now.
It is fail-open: a model failure writes nothing and raises `WARN-0029`. When
approve meets an unrated task anyway, its refusal says the ratings were never
proposed and who proposes them, and names `--complexity`/`--risk` second, as
the override.

**Ratings never move status**, and nothing requires them to claim or spawn a
task. They stay editable at any status. `task show` always prints them,
`unrated` included; `task list`/`task next` filter on them (`none` means
unrated), and `task list --sort complexity|risk` puts unrated last.

They replaced `tier`, which was the same judgment under another name. Tier
values were dropped rather than mapped, because a mapped value would read as a
rating someone had ratified.

---

## Delivery: where finished work goes

A task's **delivery** says where its work goes when it is done, and who merges
it. It is a separate axis from type: an upstream fix is still a bugfix.

| Delivery   | Where the work goes | How it leaves | Settles as |
|------------|---------------------|---------------|------------|
| `land`     | Merged into this project | `endless worktree land` | `assumed` |
| `pr`       | A pull request the user's team (or client) merges | `endless worktree push` | `merged` |
| `upstream` | Submitted at arm's length to a maintainer outside the team | `endless worktree push` | `merged` |
| `outcome`  | Findings read in Endless (research, brainstorm) | `task complete` | `completed` |

Each type allows some deliveries and has a default: todo and bugfix allow
`land`, `pr` and `upstream` (default `land`); epic and release allow `land`;
research and brainstorm allow `outcome`. A plan task's delivery is checked
against the type it becomes, and carries over when it is approved.

A task's delivery is its own, when set; else its project's default; else its
type's. A project names a default in `.endless/config.json`:

```json
{ "delivery": "pr", "receiver_uses_endless": "off" }
```

`receiver_uses_endless` says whether the people who merge the work use
Endless. Unset, each delivery keeps its own default: `pr` assumes they do,
`upstream` that they don't. When they don't, the work must go out on a clean
branch free of Endless's files and ids, which Endless cannot build yet, so
`worktree push` refuses it.

```bash
endless task add "..." --delivery pr ...            # this task's own delivery
endless task update <id> --delivery upstream        # change it
endless task update <id> --delivery inherit         # back to the project's (or type's) default
endless task list --delivery pr,upstream            # filter by resolved delivery
```

### Submitting a pr or upstream task

The end of the lane differs only after the user's verify. A `pr` task is
verified exactly like a land: reconcile, `unverified`, the user's own
`endless task verify` moves it to `unlanded`. Then, instead of `worktree land`,
**the user** runs `endless worktree push <id>`: it pushes the task branch as it
is (never forced), opens the pull request through `gh` after the user confirms
its title and body, records its URL and who it waits on, and moves the task to
`awaiting`. `worktree land` refuses a task that submits, and `worktree push`
refuses one that lands. An agent never pushes: it speaks for the user outside
Endless.

While `awaiting`, the task waits on someone outside Endless. `waiting_on`
names who: forge logins (the requested reviewers), or the role `maintainers`
when nobody is named yet, meaning whoever can merge into the pull request's
base repository. Each viewer sees the task as waiting on them when a login is
theirs, or the role is listed and they can push to that repository.

`endless pr sync [<id>]` reads each awaiting task's pull request once:

- merged → `merged`
- closed without merge → `declined`, with the closer's words kept as the task's
  `denial` (separate from `reason`, which is the user's)
- a review asking for changes → `underway`: the next round runs the same lane
  again, and the next push appends to the same pull request
- otherwise, who it waits on is refreshed

Nothing polls: sync runs only when asked. `task update --pr-url`, `--waiting-on`
and `--denial` record the same facts by hand.

```bash
endless pr list                  # every pr/upstream task, every project, planned through awaiting
endless pr status                # the same view, drawn for a terminal pane
endless pr monitor               # kept live, e.g. in a tmux window in endless-console
endless pr sync                  # record merges, closes and review requests
```

When a maintainer asks for a pull request to be split, file each new piece
with `task add --type plan --split-from <id>`.

## Reporting to your user

{{if .report_gate}}**Every reply you send your user goes through the minimizer first.** Write the
reply you mean to send — exactly as you would send it, tables and code blocks
and all — to a file, then:

```bash
endless task report [<id>] --draft-file <path>
```

Send that command's output as your **entire final message, verbatim**. No
preamble, no framing sentence, nothing after it.

The task id is **optional**. Pass it to attribute the report; omit it when you
have nothing claimed. An unclaimed quick question is exactly where sprawl
happens, so the channel covers it too. The command never changes the task's
status.

### Why a second party

The previous design took a structured payload — `verify`, `notes`, `questions` —
and rendered a block you appended to your own prose. Two output channels
existed, so content landed in the cheap one: sessions wrote the verify command
in prose and then told `task report` there was nothing to report.

Every variant of that design fails identically, because in all of them the agent
decides what to volunteer — which means the agent is judging its own output in
the same breath as writing it, and judging generously. An adversarial minimizer
is a **second party**. That is the whole fix.

### It is not a length limit

Its objective is to delete what your user did not ask for, not to make the
reply short. A discussion your user asked for survives at whatever length it
takes; a single question gets a single answer and nothing else, however well
written.

Four invariants are guaranteed: markdown tables survive byte for byte, fenced
code blocks survive byte for byte, a command your user is meant to RUN always
survives, and a direct question gets its direct answer.

### Your draft is never lost

```bash
endless task report --raw        # prints your draft back, unchanged
```

This is what lets the minimizer be maximally aggressive at zero risk — nothing
is destroyed, only hidden. If it cut something your user genuinely needs, you
get **one appeal per turn**: re-run with a draft that argues for the missing
content. The appeal goes through the minimizer too.

### It is enforced

A Stop hook blocks a final message that differs from the command's output, and
blocks a turn that produced a reply without running the command at all. The
second is the one that matters — an enforcement you only meet by opting in
enforces nothing.

The gate fails open wherever it cannot prove a violation: unregistered projects,
Agent-tool subagents (their final message is a return value to the parent, not a
handoff), turns with no assistant text, and any session it cannot resolve. When
its bounce budget is spent it lets the turn end and **says so to the user**, so
a surrender is never mistaken for compliance.

Switch it off per project with `"report_gate": false` in `.endless/config.json`.
It defaults **on**, and it deliberately does not live in `.claude/settings.json`
— a gate an agent can switch off in the course of normal work is not a gate.

The channel runs only under an agent harness Endless **supports** — today,
Claude Code in a terminal, and nothing else. A session in the Claude Code
Desktop app, an IDE extension, or any other host is neither told to use the
channel nor gated by it, whatever `report_gate` says: the two are independent
vetoes and both must say yes. It is an allow-list, so a harness nobody has seen
yet lands outside the channel rather than silently inside it.

One consequence worth knowing: `endless task spawn` opens a **tmux window**, so
the session it hands off to is a terminal Claude Code one and gets the contract
regardless of which harness ran the command. `endless task claim` renders its
handoff in the claiming session's own process, so that one does follow the harness.

### Telling the minimizer how it did

Your user annotates a reply by writing a **`$TOKEN`** as the first token of a
line, optionally scoped to a quoted span:

```
$BLOAT "the whole second paragraph"
$JARGON "load-bearing" and "at its core" — stop using these
$GOOD
```

**The vocabulary is open.** Any word works; the four that ship (`$CUT`,
`$BLOAT`, `$WRONG`, `$GOOD`) are examples, not a list. A closed vocabulary is
only worth its consistency if the user can recall it mid-complaint, and one they
cannot recall produces no label at all — which is strictly worse, because label
supply is upstream of everything else in the loop. Consistency is leaned on
rather than enforced: when a new token clusters near one already in use, you will
be asked in band whether the two mean the same thing. Ask your user; they may
answer or ignore.

Every label attaches to the preceding turn's corpus row. A bare token is
recorded, not refused — under a free vocabulary the word IS the account.

The sigil is what buys immunity, and it is why the token must lead the line.
`WRONG:` and `GOOD:` at line start are exactly what a user naturally types as a
prose label; one character makes the signal unambiguous. `CUT the scope` does not
fire, a fenced code block containing `$PATH` does not fire, and `$PATH=/usr/bin`
does not fire.

Labels do **not** score prompts. They calibrate the judge that does — see
`endless minimizer status`.

### When the output arrives as two options

On a sampled fraction of turns `task report` emits **two** minimizations of your
draft rather than one:

```
─[Option A of B]────────────────────────────────
…
─[Option B of B]────────────────────────────────
…
```

Send it verbatim, exactly as you would send one. **You do not pick** — choosing
one yourself destroys the comparison, which is the only place the loop gets a
real counterfactual. Your user replies `$A` or `$B`, and may add a span:
`$B "this sentence"` means "B wins, and that span is still bloat".

Each option is previewed inline; either can be read in full with
`endless session turn A -p` / `endless session turn B -p`. The pair also asks
whether your user wants these more or less often (`$MORE` / `$LESS`) — that is
the only control over the sample rate, and it is deliberately not a config knob.

### The `$FULL` escape hatch

When your user wants an answer that bypasses the minimizer entirely, they type
**`$FULL`** as the first token of a line. That licenses **one** response,
answered fully and unconstrained — it does not go through the minimizer at all.

`$FULL` is a *directive*, not a label, so unlike a token it may stand alone or
carry the question with it: `$FULL why did the rebase conflict?` The other
directives are `$A` / `$B` (pick between paired options) and `$MORE` / `$LESS`
(how often to see pairs).

It is **not a mode switch**. The next turn returns to the default.
{{else}}**This project has the report channel off** — the default unless
`.endless/config.json` sets `{"minimizer": {"enabled": true}}`. There is no `endless task report` step here and no Stop
hook holding your turn against one. Write your reply and send it.

The command still runs if you invoke it — a gate-off project is opting out of
enforcement, not banning the command — but nothing routes you to it and nothing
reads what it returns, so nothing here sends you there.

What your user is owed does not change. A command they have to RUN, a table, a
fenced code block, and a direct answer to a direct question all have to reach
them, whatever else you leave out.

Turning the channel on is one key: set `{"minimizer": {"enabled": true}}` in
`.endless/config.json`. It defaults **off**, and the switch deliberately does not live in `.claude/settings.json` — a gate an agent can
switch off in the course of normal work is not a gate.

The channel also runs only under an agent harness Endless **supports** — today,
Claude Code in a terminal, and nothing else. The two are independent vetoes and
both must say yes.
{{end}}
---

{{if .report_gate}}## The minimizer's autoresearch loop (`endless minimizer`)

The minimize prompt is not a constant. A background job scores every reported
turn, generates challenger prompts, replays them against the champion over a
frozen slice of the corpus, and promotes the winner. Nobody approves a promotion
— the user supplies ground truth in the flow of work (labels, and picks between
paired options) and the loop improves itself around them.

You will rarely type any of this. It matters to you for two reasons: the prompt
your draft meets today may not be the one it met last week, and `--raw` is still
the answer when something is missing.

```bash
endless minimizer status              # champions, sampling, judge calibration
endless minimizer variants            # the prompt lineage; `*` is in force
endless minimizer show <hash>         # one variant in full
endless minimizer rollback            # undo a promotion — a pointer move
```

Three things are tuned jointly, per task type: the prompt text, a JSON **fetch
policy** (what the minimizer is shown of what the user already has — their task
plan, their session status, the replies they already read), and a **bypass
threshold** below which a short draft skips the minimizer entirely.

Promotion is decided by paired replay over a frozen corpus, never by a rolling
average. Rolling metrics — `status` prints keep-ratio by draft size — are an
alarm, not a verdict: a rolling mean improves whenever the work gets easier.

Turn the loop off per project without turning the gate off:

```json
{"minimizer": {"enabled": true, "optimizer": false}}
```

`"report_gate": false` is still read as `{"enabled": false}` so a project that
opted out under the old name stays opted out.

---

{{end}}## Removing and moving

```bash
endless task remove <id>                             # warns if it has children
endless task remove <id> --cascade                   # also remove descendants
endless task list --removed                          # what has been removed
endless task move <id> --parent <parent_id>
endless task move <id> --root
endless task move --children-of <id> --root
endless task clear <id> --<field>                    # clear a single field
```

**`remove` does not delete the row — it marks it removed.** The id is therefore
never re-minted: the allocator counts past every removed task, so an id that was
used once is used once forever.

That matters because several tables deliberately outlive their task and carry no
foreign key on it — `session_tasks`, `session_notices`, `task_landings`. While
ids were re-freed, a later task taking a freed id silently inherited those rows
and reported them as fact. Retention closes that at the source.

What you see:

- The task disappears from every listing — `task list`, `task next`,
  `session status`, the monitor, search.
- **`endless task show <id>` still renders it**, marked `⊘ REMOVED`. An id that
  is now a hole explains itself instead of erroring.
- **`endless task list --removed`** lists the removed set. It *replaces* the live
  listing rather than adding to it, so the two never interleave.
- Undelivered change notices about the task are dropped (delivered history
  stays), and any session pointing at it has its active task cleared. Landing
  history survives — it is audit data, and the retained row is what explains it.

**`remove` refuses while the task still has relations.** Relation rows
carry no foreign key on their task endpoint, so they survive the removal. The
refusal names the exact `unlink` command that clears each one:

```
E-101 has 2 relation(s).
Removing would orphan them — relation rows survive a task delete, and
task ids are reused, so a later task inheriting one of these ids would
inherit its relations too. Unlink them first:

    endless task unlink E-101 --to E-102 --type cleans_up
    endless decision unlink ED-42 --to E-101 --type documents
```

Deny rather than cascade: a severed relation cannot be reconstructed, and a
refusal costs one command. Every relation type, no exemption — `relates_to`
included. There is deliberately no flag to remove a task *and* its relations in
one step; `--cascade` is about children and only widens which tasks get checked
(the whole descendant set, so removing a parent cannot bypass the guard).

Rows orphaned before this landed are cleaned up by `reconcile` — which runs on
`endless project list` / `project scan` — and it prints what it removed.

---

## Open questions

A question you cannot answer yourself, and that nobody is live to answer, goes
on the task as a row — not in chat, where it scrolls away, and not into the
plan as a guess.

```bash
endless question ask <task> "Question one?" "Question two?"   # one series
endless question list <task>              # open questions on one task
endless question list [--project <name>]  # open questions everywhere (or on one project)
endless question list <task> --all        # every status, answers included
endless question answer EQ-<n> "The answer" [--by user|ES-<n>]
endless question withdraw EQ-<n>... --reason "..."    # you, the asker, retract it
endless question reject EQ-<n>... --reason "..."      # the premise is wrong (status: invalid)
endless question supersede EQ-<n>... --reason "..."   # rolled into a later series or the plan
```

- **A question belongs to the task**, not to the session that asked it. It
  outlives its asker; `asked_by_session` is provenance only.
- **Questions asked together share a series** — the round number, 1, 2, 3 per
  task. Ask a round in one `question ask` call so it stays one series.
- **Statuses:** `open` → `answered` | `withdrawn` | `invalid` | `superseded`,
  and `answered` → `superseded`. Nothing returns to `open` and nothing is
  answered twice: a changed answer is a new question in a new series, so the
  record of what was first decided survives.
- **Every close without an answer says why.** `withdraw`, `reject` and
  `supersede` all require `--reason`, stored in its own column, never in the
  answer. A superseded question that had an answer keeps it and gains the
  reason.
- **Say who answered.** `--by user` when you are relaying the user's answer,
  `--by ES-<n>` (your own session) when you settled it as a peer. From a plain
  shell it defaults to `user`; from an agent it is required. Peer-settled
  questions get rows too, so what two sessions decided between themselves stays
  reviewable.
- **The plan stays authoritative.** An answer is not in force until you fold it
  into the plan (`task update --plan-file`). Then supersede the questions it
  settled, so the old series stops reading as live.
- **An open question parks the task.** While any question is `open`, `task
  claim` and `task spawn` refuse the task and `task show` renders it `Parked:`
  with the questions listed. Answer or close each one to release it.

---

## Relations between tasks

```bash
endless task block <a> --by <b>                      # A is blocked by B
endless task unblock <a> --by <b>
endless task relations <id>                          # all relations for a task, one Links: section
endless task deps <id>                               # alias of task relations
endless task link <a> --to <b> --type implements     # create a typed link
endless task unlink <a> --to <b> --type implements
```

### When to use each relation type

| Type            | Use when                                                                                                                  |
|-----------------|---------------------------------------------------------------------------------------------------------------------------|
| `blocks`        | A's work cannot start (or cannot land) until B is done. Strict ordering. **Refuses, with no override** — while any blocker is not terminal, `task claim`, `task spawn`, `task prime` and `worktree land` refuse the blocked task, naming every blocker and its status (land skips the check only on a re-run whose branch is already merged, and for `--record-only`); `--out-of-order` does not cover it, and no flag does. If a block is wrong, remove it with `task unblock <task> --by <blocker>`; an agent may do that on its own judgment. Use `task block` rather than `task link --type blocks` — it's the same thing with a friendlier surface. |
| `precedes` / `preceded_by` | A should be done before B, but B is not hard-blocked: landing B first breaks nothing, it only wastes work or touches code A then deletes. **Refuses, but can be overridden** — while A is unfinished (not terminal), `task claim`, `task spawn` and `task prime` refuse B, naming A and its status; `--out-of-order` overrides that one refusal (A is still listed, in yellow on stderr) and nothing else. Running out of order is the user's call: an agent that meets the refusal stops and asks rather than passing the flag itself. The auto-spawn and auto-prime jobs never pass it, so they skip B until A finishes. It is still not `blocks`: `task next` still offers B, and `blocks` is the hard dependency with no override. `task show` labels it "Should precede" / "Should follow", and `session status` draws it as `A -> B`. Record it sparingly and for a durable reason (wasted work, deleted code), not as general opinion; when either task changes materially, reconsider its ordering edges. |
| `conflicts_with` | A and B must not run at the same time — their plans touch the same files — and neither must precede the other. **Symmetric**: one stored row, shown as "Conflicts with" on both tasks, with no inverse name. **Advisory only**: it does not block or refuse anything, and `task next` still offers both. `session status` draws it as `A <> B`. Record it when two plans are known to overlap before either has a worktree; once both have worktrees `session status` detects the overlap on its own, and the declared row may be removed or kept. A `blocks` or `precedes` edge between the same pair wins the drawing. |
{{if .releases}}| `ships_in` / `ships` | A's work ships in B, a `release` task. **Gates exactly like `blocks`**: while A is not terminal, B cannot be claimed, spawned, primed or landed, and `task next` omits it. Stored as its own type so "what ships in this release" is a plain query and release grouping is never mistaken for ordinary blocking. `task show` labels it "Ships in" on A and "Ships" on the release. The target must be a `release` task. You rarely link it by hand: auto-join does it (see **Release tasks** below). |
{{end}}| `relates_to`    | A and B share context but neither blocks the other. The weakest typed link. Reach for it when nothing more specific fits. |
| `implements`    | A is the implementation of a plan, idea, or decision recorded in B. Common pattern: B is type=`plan` or type=`decision`, A is the work. |
| `cleans_up` / `cleaned_up_by` | A handles a loose end discovered while working on B. **This is the canonical "follow-up" link** — use it for follow-up tasks filed mid-stream. (We considered `follows_up` and rejected it in favor of `cleans_up` to keep the vocabulary tight.) |
| `documents`    | A is a decision that explains B. Auto-created when you pass `--about <task>` to `endless decision add`.              |
| `supersedes`    | A supersedes B. Record it with `task supersede B --by A`, which sets B to `superseded` — or holds B's status if B's work was already reported, since the status it earned is still true. |
| `split_from` / `split_into` | A was split off from B: one deliverable cut in two, as when a maintainer asks for one pull request to become several. `task add --split-from <B>` files A already linked, usually as a plan task. `endless pr list` groups a split's pieces together. Not `cleans_up`, which is follow-up work found along the way. |
| `duplicates` / `duplicated_by` | A and B were filed for the **same concern** — two descriptions of one piece of work, not two pieces. A is the redundant filing; B is the one kept. |

**Quick decision tree:**

- *"B has to be done before A can land"* → `blocks`.
{{if .releases}}- *"A's change goes out in release B"* → `ships_in` (usually recorded by auto-join).
{{end}}- *"Do B first — doing A first wastes work — but A could start"* → `precedes` (B precedes A).
- *"A and B edit the same files; don't run them together"* → `conflicts_with`.
- *"I noticed an issue while doing B; here's a separate task A to fix it"* → `cleans_up`.
- *"A is the work and B is the spec/decision behind it"* → `implements` (or `documents` if B is a decision).
- *"A and B are the same task filed twice"* → `duplicates`.
- *"A is one piece of B, which was asked to be split"* → `split_from`.
- *"They're related, no firm dependency"* → `relates_to`.

If you find yourself reaching for an undocumented type or `relates_to` for everything, that's a signal — surface it to the user.

### `duplicates` vs `supersedes` vs `relates_to`

The three are easy to confuse, and picking the wrong one loses the fact you were
trying to record:

- `supersedes` says B **was** the work and A **took over** from it — the concern
  moved, usually because B's approach was wrong or its scope changed. Two
  distinct pieces of work, one handing off to the other.
- `duplicates` says there was only ever **one** piece of work, described twice.
  Nothing handed off; a second filing simply should not exist.
- `relates_to` says they share context. It is true of duplicates too, which is
  why it is the wrong answer — it is true of almost everything, so it records
  nothing.

Recorded, not enforced: linking `duplicates` changes no status. Close the
redundant task separately — `obsolete` when nothing replaced it, and for work that
was already reported the relation *is* the record, exactly as with `supersedes` (see
the `obsolete` row in [Task statuses](index.md#task-statuses)).

```bash
endless task link E-101 --to E-102 --type duplicates     # E-101 is the redundant filing
endless task link E-102 --to E-101 --type duplicated_by  # same row, written from the keeper's side
endless task update E-101 --duplicates E-102             # same fact, no --type to remember
```

Once the redundant task **is** closed, the relation rides along with its status
— `obsolete (duplicates E-102)` in `task show` and `session status`, and as a
`duplicates` key in their `--agent` and `--json` modes. This is the same rule
`supersedes` follows, applied for the same reason: a terminal status reads as the
end of the story, and `obsolete` alone says "no longer needs doing" rather than
"already being done over there". It follows that rule's exception too: the human tables
render the bare status, for the column-width reason given above.

The note appears **only** beside a terminal status, and only on the redundant
task — never on the one that was kept. `--json` emits it either way, because
JSON is data and a display rule has no business hiding a fact from a consumer.

---

## Verbs

Verbs are the registered action words that may start a task title. When you `task add`, Endless validates that the title begins with a registered verb.

**Why:** verb-first titles enforce that every task names an action — "Fix login redirect", "Refactor task_cmd", "Document the guide command" — rather than vague nouns like "Login bug". This makes task lists readable at a glance.

```bash
endless verb list                                    # all registered verbs (project + machine layers)
endless verb add <verb>                              # register a new verb
endless verb update <verb>                           # correct a registered verb's definition or category
endless verb remove <verb>                           # remove (with confirmation)
```

`verb update` changes only the fields you pass — `--definition`, `--category`
(repeatable), or both — and leaves everything else exactly as it was. Reach for
it instead of remove-then-add, where a field you forget to restate is silently
rewritten rather than left alone; that is how `brainstorm` came to be
registered as an `action` verb, which then made a `--type brainstorm` task
refuse a title led by the word "brainstorm". `--category` replaces the whole
set, so `--category action --category investigation` is how a verb becomes a
dual.

The correction is written to the layer you are addressing — the project's
`verbs.jsonl` by default, the machine's under `--machine-only` — even when that
layer had no entry for the verb. A built-in verb corrected that way gets a new
line carrying only the corrected fields; the rest still resolves from the
built-in, so `endless verb update research --category action` keeps
`research`'s definition. The other layer is kept in step only when it already
carries the verb, so correcting a verb that arrived with a clone does not
install it machine-wide.

When the first word of a title isn't a registered verb, `task add` shells out to `claude --model haiku -p` and asks whether the word is a verb. On a `YES: <definition>` reply, Endless auto-registers the verb on the fly and lets the title pass — you'll see a `• Auto-registered verb '<word>': <definition>` line before the task-added line. On `NO` (or any failure: missing binary, timeout, malformed reply), `task add` falls through to the standard error.

When `task add` rejects a title:

1. **Pick an existing verb** — run `endless verb list`, find one that fits.
2. **Register a new verb manually** if haiku said NO but you disagree: `endless verb add <verb> --definition "..."`. Use sparingly — the verb list is a contract for readability.
3. **`--force`** bypasses validation. Don't habituate to this — it's an escape hatch, not a workflow.

Verbs are stored in `verbs.jsonl` at the project root (one JSON object per line) and auto-commit to `main` directly (they're treated as global-config artifacts, not task work). The line-oriented format lets git auto-merge concurrent verb additions via the `merge=union` driver in `.gitattributes`. A legacy `verbs.json` array, if present, is migrated to JSONL automatically on first load.
