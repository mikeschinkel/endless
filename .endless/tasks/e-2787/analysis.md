# Analysis

Delivery came out of the E-2768 brainstorm. Type answers what kind of work a
task is. Delivery answers where the work goes and who merges it. An upstream
fix is still a bugfix.

## Answered in planning (Mike)

- **Q1: the waiting state is a status, `awaiting`.** A relation or a PR-state
  field would leave status at `unlanded`, which says "only the land is left".
  That's false while a PR is under review.
- **Q2: a merge settles the task as a new terminal status, `merged`.** A PR
  closed without merging moves the task to `declined`. The external party's
  closing text is recorded in `task_content` under a new name,
  `close_comment`, so their words stay separate from a reason you give.
- **Q3: your own verify must pass before a submit.** Submitting is allowed
  only from `unlanded`, as land is today. Early-feedback draft PRs are not
  supported.
- **Q4: Endless opens the PR through `gh`.** E-2792 later moves forge access
  behind its adapter. The E-2768 synthesis had rejected `gh` because of the
  secrets work. Mike chose it for now.
- **Q5: a split-off task links with a new `split_from` / `split_into` pair.**
  `cleans up` means follow-up work found along the way, not one deliverable cut
  in two, and `relates to` can't be grouped on.
- **Q6: all three surfaces.** A new `pr list` command, plus `pr status` and
  `pr monitor` that can run in a tmux window in endless-console, plus a
  `--delivery` filter on `task list`. In `session status`, an `awaiting` task
  is dimmed when nothing depends on it and bright when something does, with a
  new glyph.
- **Q7: every type declares its allowed deliveries and its default.** Research
  and brainstorm get `outcome`. This replaces the type table's `Retention`
  property, so how work leaves Endless is declared in one place. That is what
  "treat land process as its own axis" asked for.
- **Q8: `waiting_on` holds forge logins.** Endless fills them from the PR's
  requested reviewers, or you set them by hand. Each viewer's own forge login
  decides whether a task waits on them. Mike raised the team case: a task one
  person files can be waiting on a teammate, so a status alone can't say "you".
  A general model of people in Endless is a separate brainstorm, E-2795.
- **Q8, added: `waiting_on` can name the role `maintainers`.** Mike pointed
  out that upstream it is often unclear who will approve a PR, so there is
  no login to name. The role means whoever can merge into the PR's base
  repository. A viewer matches it when the forge says they can push there.
  It is set when a PR has no requested reviewers. Rejected alternatives:
  - listing the repository's collaborators: the forge only lets people
    with access list them, which an upstream contributor usually lacks
  - guessing reviewers from CODEOWNERS: many repositories have no CODEOWNERS
    file, and it would be a guess presented as a fact

- **Whether a clean branch is needed depends on the receiver, not the
  delivery.** Mike raised a contractor at a company slow to adopt tools: they
  want Endless, and the team won't or can't adopt it, so their `pr`
  submissions need a clean branch too. The deciding fact is whether the
  people who merge the work use Endless. Each delivery declares a default
  (`pr`: they do; `upstream`: they don't), and the project overrides it in
  `.endless/config.json`. Two alternatives were rejected:
  - a fifth delivery such as `pr-clean`: it would cross two axes, so every
    combination would need its own slug
  - a per-task flag: the answer is the same for every task in a project,
    because it is a fact about the people who merge, so it would be repeated
    on every task

## Decided without asking

- **Deliveries are a Go table mirrored to SQL,** like task types and statuses.
  The Go table is the source and VerifyIntegrity checks the mirror.
- **`tasks.delivery` is nullable and means "inherit",** so existing rows
  resolve exactly as today, with no backfill.
- **The project default lives in `.endless/config.json`** because it is the
  project's committed config, shared by a team. E-2789's fork registration
  sets it to `upstream`.
- **A plan task's delivery is checked against its `becomes` type** and carries
  over on conversion. A PR still at the plan stage is listed.
- **`worktree push` is user-only,** like `worktree land`, and like ED-1703
  (proposed) for upstream. This task applies it to `pr` delivery too, because
  a push is outward-facing either way.
- **`pr sync` runs on demand through `gh`.** Q8 needs the reviewer logins, and
  recording a merge by hand for every PR is the manual step Q4 chose to avoid.
  Polling and the adapter stay with E-2792.
- **One PR per task.** A second PR comes from a split, which is a new task.
- **`awaiting` blocks dependents; `merged` unblocks them.** `awaiting` work
  isn't merged; `merged` work is.
- **The PR list reads through `endless-go`.** The project rules forbid new
  SQLite access in Python.
