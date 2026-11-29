# E-2680 synthesis: how `endless project release` releases a project

## The problem being solved

Tasks whose work ends in a release don't prepare for it. The release gets
bolted on after `unverified` as a post-land item and a hand-written one-off
script (E-2674's `release.sh`). Committing that script after the land broke
land and verify until the task was reopened. That friction between Mike and a
rule-abiding agent is the motivation. A per-project `release.sh` was rejected
because it repeats the verify.sh → verify.toml path: duplication across tasks
that ends in a declarative file anyway. This design goes straight to
`release.toml`.

## Endless offers releasing; it does not own it

Releasing is opt-in per project, and a project can opt in later (e.g. at its
first alpha). For projects whose workflow fits, Endless simplifies releasing,
and handoff docs can treat preparing a release as part of a task's objective.
Projects that don't release see nothing about it in their guides.

## Mechanics: three layers, all needed

1. **The PROJECT's `release.toml`**: version scheme, tag format, and per-module
   sections for multi-module repos (go-dt, go-dt/dtx) giving each module's tag
   prefix and whether its GitHub release is marked Latest
   (`gh release create --latest=false` for submodule tags). It also holds the
   CHANGELOG setting and the CI gate setting.
2. **Named release kinds that the PRODUCT ships** (`go-module` first). Each kind
   reads its parameters from `release.toml`, so two people who release Go
   modules differently can both use `go-module`. A kind without parameters
   would be too limiting.
3. **Hooks** as the escape hatch for anything a kind doesn't cover.

**The CLI does the deterministic work, not the agent.** The agent supplies the
version and the release description. The command writes the CHANGELOG entry,
checks the CI gate, dispatches the release, follows the run to success or
failure, and records the result.

- **CHANGELOG is opt-out.** It defaults to a Keep a Changelog–style file
  maintained by Go code. A project turns it off or hands formatting to a hook,
  e.g. when it has a special format.
- **The CI gate is optional per project** and off for projects with slow test
  suites. The command checks before dispatching that `test.yml` passed for the
  commit being released. In the repo, `release.yml` gets a gate job that
  requires a successful `test.yml` run for the same HEAD commit (`gh run list
  --workflow test.yml --commit "$GITHUB_SHA" --status success`) instead of
  running the tests a second time. Mike chose the gate job over a `workflow_run`
  trigger (which makes releasing automatic) and a reusable workflow (which
  re-runs the tests).

## A release is a task: the new `release` task type

Endless has no project-level actions besides tasks, so a release is a task of
a new type, `release`.

- **Title:** "Next release after vA.B.C", or "Next release of <module> after
  <tag>" in a multi-module repo. It is not "Release vX.Y.Z": the version is a
  field confirmed during the release, not the task's identity. For a project's
  first release, the session asks whether v0.1.0 is okay; there's no config
  setting for a one-time choice.
- **Grouping:** a new relation, `ships_in`, links a contributing task to its
  release. It gates exactly like `blocked_by`, but stays distinct so that
  "what shipped in vX.Y.Z" is a query and release grouping isn't confused with
  ordinary blocking. Grouping avoids several releases in a row that could have
  been one.
- **Preparation moves onto the release task.** For a Go module, preparing means
  deciding the next version and drafting the release description. The release
  task drafts the description from its contributing tasks and confirms the
  version. Contributing tasks only need to be assigned, so ordinary handoffs
  barely change.
- **Version:** whoever creates the release task may propose a version. The
  release task confirms whether the change is breaking (E-2445's API-diff
  proposal is the natural input for `go-module`). If the diff disagrees with
  the proposal, the session **stops and asks**. Mike can override for reasons
  outside the code ("7.0.0, not 6.5.0, for marketing"). The override and its
  reason are recorded in the release's `release.toml` so a later session
  doesn't "fix" it back.

## Lifecycle: land first, then release; results go to the ledger

- The release task writes `.endless/tasks/e-NNN/release.toml` (proposed
  version, notes, covered tasks) plus any CHANGELOG change on its branch. That
  is **landed before** the release, so the tagged commit contains its own
  release record.
- Running the release is a post-land item, which fits the existing
  `unlanded → landed → assumed` lifecycle.
- **The result (tag, URL, run status) is recorded to the ledger and SQLite by
  `endless project release`, never by a commit.** A commit after the land is
  exactly what broke E-2674. The ledger record is a convenience for queries;
  GitHub remains discoverable as the source of truth.
- The command runs until the release succeeds or fails. If it's interrupted,
  re-running it first checks against GitHub what happened to the last attempt
  and dispatches only if nothing went out, so the ledger never stays "in
  progress".

## Who runs it

For now Endless orchestrates and prepares, then hands Mike the
`endless project release` command to run. Automated releases are a later step.

## How tasks join a release

- **At `task add`** in an opted-in project, a task joins automatically:
  - one open release: it joins that one;
  - none open: the command creates "Next release after vA.B.C";
  - several open: the caller must pass `--release E-NNN`, and the command warns.

  The command's output says which of these it did. Multiple open releases per
  project are allowed.
- **Which tasks join.** Brainstorm, research and plan tasks never join. `later`
  tasks don't join until they are promoted to `now`; at that point the same
  rules apply. (The `next` phase is going away.) Docs tasks are **not**
  excluded by type: README and godoc ship with a Go module. The test is
  whether a task changes what ships. `--no-release` is the escape for tasks
  that don't.
- **Freeze on claim.** Once the release task is claimed, new tasks no longer
  join it automatically; they go to the next release. When a task would have
  joined a frozen release, `task add` messages that release's session
  (SendMessage via `claude -p`) so it can decide whether to include the task.
- Assigning on land was rejected: once a task has landed, the reason for
  assigning it (blocking the release until it lands) no longer applies.

## Open points carried into the follow-ups

- Mike agreed with the GitHub "Latest" point; that a release is per module in
  multi-module repos is the natural consequence but was not explicitly
  confirmed. It is settled in the `release.toml` schema task.
- How hooks are declared and invoked, and the full schema, are left to the
  schema task.
- Language split: Python owns the Click CLI; the deterministic release work
  (gh calls, CHANGELOG writing, ledger events) probably belongs in endless-go
  next to E-2445's version-proposal commands. Settle that in the command task.
- A general aim Mike stated in this session: in all of Endless, have CLI
  commands do the work whenever they can, so an agent doesn't have to.

## Follow-ups

Two tasks, consolidated per ED-1550:

- **E-2687**: the release task type, the `ships_in` relation, auto-join/freeze/notify, and release-aware handoffs and guides (relates to E-2670, user-defined task types).
- **E-2689**: the `release.toml` schema and `endless project release` with a `go-module` kind: the CI gate, version confirmation against the API diff, CHANGELOG, dispatch and follow, ledger recording, and the reference `release.yml` gate job (relates to E-2445).

Decisions (proposed): ED-1683, ED-1684. ED-1685 (guide material, folded into E-2687) and ED-1686 (implementation detail of E-2689) were rejected.
