# Plan: delivery attribute (land, pr, upstream, outcome)

## Delivery as its own axis

A new Go package, `internal/delivery`, declares the deliveries in one table of
struct literals, the same way `internal/tasktype` declares types, and the
`deliveries` SQL table mirrors it (VerifyIntegrity checks for drift). Each
delivery declares the properties that code branches on (ED-1623), never its
name:

| delivery | merges_locally | submits_externally | receiver_uses_endless (default) | settles_as |
|----------|----------------|--------------------|---------------------------------|------------|
| land     | yes            | no                 | n/a                             | assumed    |
| pr       | no             | yes                | yes                             | merged     |
| upstream | no             | yes                | no                              | merged     |
| outcome  | no             | no                 | n/a                             | completed  |

Whether a submission needs a clean branch is not a property of the delivery
on its own. It depends on whether the people who merge the work use Endless.
A contractor may use Endless on a team that doesn't, and a project's upstream
may itself use Endless (E-2220). So each delivery that submits externally
declares only a default for `receiver_uses_endless`. A project overrides it in
`.endless/config.json` (`"receiver_uses_endless": false`). A task needs a
clean branch when its delivery submits externally and the resolved
`receiver_uses_endless` is false.

The task-type table drops `Retention`. Each type declares instead the set of
deliveries it allows and its default delivery:

- todo, bugfix: land, pr, upstream (default land)
- release, epic: land
- research, brainstorm: outcome
- plan: none of its own. A plan task's delivery is checked against the allowed
  set of the type it becomes, and carries over when it converts. This is what
  lets the PR list show a PR still at the plan stage.

`Lands()` and every check that read `Retention` now read the task's resolved
delivery (`merges_locally`), or the type's allowed set where there is no task.

## Resolving a task's delivery

`tasks.delivery` is a nullable column. NULL means "inherit". The resolved
delivery is the task's own value if set. Otherwise it is the project default
from `.endless/config.json` (`"delivery": "<slug>"`), when the task's type
allows that default. Otherwise it is the type's default. Setting a delivery
the type doesn't allow is refused. Existing rows stay NULL, so they need no
backfill and resolve exactly as today.

Flags: `--delivery` on `task add` and `task update`. A delivery change goes
through the event pipeline (`task.fields_updated`), the same as `no_release`.

## Lifecycle for pr and upstream

Two new statuses go in `internal/taskstatus/transitions.go` and the generated
lifecycle diagram:

- `awaiting`: submitted to an external party, waiting on them. It still blocks
  dependents.
- `merged`: terminal. The external party merged the work. It unblocks
  dependents, like `confirmed`, `assumed` and `completed`.

New edges, legal only for a task whose delivery submits externally:

- `unlanded → awaiting`: the user submits (`worktree push`)
- `awaiting → underway`: a review asks for changes
- `awaiting → merged`: the PR merged
- `awaiting → declined`: the PR was closed unmerged. The external party's
  closing text is stored in `task_content` under the new name
  `close_comment`, separate from `reason`.
- `awaiting → revisit / obsolete / superseded`, `merged → revisit / declined /
  obsolete`, matching the existing reopen and abandon edges

A review round runs `underway → unverified → unlanded → awaiting` again: the
user verifies, then pushes, and the push appends commits to the same branch
and PR.

`worktree land` refuses a task whose delivery does not merge locally, and
names `worktree push`. `worktree push` refuses a land task.

## Submitting: `endless worktree push <id>`

User-only, like `worktree land`. It runs only from `unlanded`, so your own
verify must pass first (Q3). On the first push for a `pr` task, it:

1. pushes the task branch as it is to the project's remote
2. opens the PR with `gh pr create`, using a title and body drafted from the
   task and shown to you for approval
3. records the PR URL in `tasks.pr_url`
4. fills `waiting_on` (requested reviewers, else `maintainers`)
5. moves the task to `awaiting`

A later push updates the same branch and PR, appending commits, and moves the
task to `awaiting` again.

When the task needs a clean branch (see above), whatever its delivery,
`worktree push` refuses and names E-2789. The clean branch and the leak gate
belong to that task. In this task, a push goes through only for a receiver
that uses Endless.

## Who a task waits on

`tasks.waiting_on` holds a list of entries. Each entry is one of three kinds:

- a forge login
- the role `maintainers`, meaning whoever can merge into the PR's base
  repository (the owner/repo taken from `pr_url`)
- free text, for someone without a forge account

`worktree push` and `pr sync` fill the list through `gh`. If the PR has
requested reviewers, the list is their logins. If it has none, which is
common upstream, where nobody yet knows who will review, the list is
`maintainers`. You can set it by hand with `task update --waiting-on`.

For each viewer, an `awaiting` task shows as waiting on them when:

- one of its logins matches the viewer's own forge login (from `gh api user`),
  or
- it lists `maintainers` and the viewer can push to the base repository (from
  `gh api repos/<owner>/<repo>`, its `permissions`)

Both lookups are cached per machine. Otherwise the task shows as waiting on
the named logins, or on "maintainers of <owner>/<repo>". A task in any status
other than `awaiting` waits on whoever holds it, as it does today.

## Recording what happens to a PR: `endless pr sync [<id>|--all]`

`pr sync` reads the PR through `gh pr view`:

- state open, with changes requested → `underway`
- state merged → `merged`
- state closed → `declined`, with the closing comment as `close_comment`
- otherwise, refreshes `waiting_on` (requested reviewers, else `maintainers`)

It runs only when asked. Polling, the per-task interval and the forge adapter
stay with E-2792, which replaces the `gh` calls.

You can also record these transitions by hand with `task update --status`, for
example when `gh` isn't available.

## Split-off PRs

A new relation pair, `split_from` / `split_into`, joins `deptype`. `task add
--split-from <id>` files the new task, usually a plan task, already linked.
The PR list groups a split's tasks together.

## Seeing PRs

- `endless pr list`: every task, in every project, whose resolved delivery
  submits externally, from planned through `awaiting`, plus recently
  `merged` or `declined` ones. Columns: task, project, delivery, status, PR
  URL, and who it waits on (you or the named logins). Reads go through
  `endless-go`, not Python SQLite.
- `endless pr status`: a one-time snapshot of the same view, laid out for a
  tmux pane.
- `endless pr monitor`: the same view, refreshed live, so it can run in a
  tmux window in endless-console.
- `task list --delivery <slug>[,<slug>]`: filters any task listing.
- `session status`: an `awaiting` task shows with its own glyph, `⧗`. It's
  dimmed when nothing depends on it and bright when something does.
