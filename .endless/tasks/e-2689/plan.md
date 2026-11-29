## Approach

**Shape.** There are two commands. Each is a thin Click wrapper in `src/endless/cli.py` (under the `project` group) that calls a new `endless-go release` command. The logic, the TOML handling and the event emission all live in Go, which fits the move of the CLI to Go (E-1063).
- `endless project prepare-release E-NNNN --module DIR --version vX.Y.Z --description-file PATH [--override-reason TEXT]` is run by the release task's session in its worktree.
- `endless project release E-NNNN` is run by the user after the release task lands.

New Go package `internal/release` (the kind, the publisher and the validation) plus `internal/releasecmd` (CLI). It calls `internal/gomod` directly.

**Project settings — no project release file.** Modules come from the repo's `go.mod` files and the kind is `go-module`. Tag prefixes follow `gomod`'s convention (`vX.Y.Z` at the root, `<dir>/vX.Y.Z` below it). The few real choices are scalar keys in project `.endless/config.json`, registered through an `internal/settings` provider:
- the test workflow (default `test.yml`); the gate has no off switch, since tests always run in the test workflow and never in the release workflow
- the release workflow (default `release.yml`)
- its version and description input names (default `version`, `description`)

**Task file.** `.endless/tasks/e-NNNN/release.toml` uses `schema = 1`, rejects unknown keys, and holds `module`, `version`, optional `override_reason`, and `description` (free-form Markdown). Only `prepare-release` writes it.

**`prepare-release`.**
- Refuses unless the task is a `release` task in an opted-in project and the module exists.
- Runs `gomod next-version` for the module. A version that differs from the proposal is refused unless `--override-reason` is given; the refusal tells the session to ask the user.
- Writes `release.toml` and adds the post-land item "Release published" to the release task.
- `worktree land` re-runs the same validation for a `release` task, so a hand-edited file is refused.

**Landing refusal.** While a release is frozen (its task is `underway` or later) and until its release is recorded, `worktree land` refuses any task whose diff touches that release's module unless the task `ships_in` that release. The module is its directory, minus nested modules. Endless's own `.endless/` paths don't count. The refusal names the two ways to include the task: withdraw its "Excludes E-NNNN" item on the release, or add an "Includes E-NNNN" item. Either one moves the `ships_in` link, and the user approves the added item as a grown item.

**`project release`.**
1. Reconcile first. If the tag exists on the remote, or a release run for this version is in flight, record or follow it instead of dispatching.
2. Otherwise:
   - Run `gomod release-check --version … --no-test` and refuse on any failure.
   - Require a successful test-workflow run on the newest commit at or before HEAD that touches anything outside `.endless/`. This is the same commit gomion's generated Release gate job (E-2695) checks, because Test skips pushes that change only `.endless/`.
   - Dispatch the release workflow with the version and description inputs.
   - Identify the run by workflow, event, head commit and creation time.
   - Follow the run to success or failure.
3. For a submodule release, re-mark the parent module's most recent release as Latest.
4. On success, emit `release.published` and settle the post-land item through `reconcile_post_land`, so the release task reaches `assumed`. On failure, record nothing and say what failed.

**Ledger.** Add a `release.published` event kind in `internal/events` (the kind constant, `ValidKinds`, the executor and projector cases, the payload). A migration adds a `releases` table: task, module, version, tag, release URL, run URL, commit, published time. Once a module has a recorded release, the title E-2687 gives an auto-created release becomes "Next release after vA.B.C", using that module's last recorded version.

**Handoff.** Fill the `release` handoff template from E-2687 with the release steps:
1. Run `gomod next-version`.
2. If it disagrees with the intended version, stop and ask the user.
3. Write the description.
4. Run `prepare-release`.
5. Report ready, handing the user `endless project release E-NNNN` to run after the land.

**Reference workflow.** Document a reference `release.yml` in the guide:
- a gate job, as gomion's generated Release workflow has (E-2695), that fails unless the test workflow passed for that commit
- the description passed through an environment variable, not pasted into `echo`

**Credentials.** How `gh` gets its credentials is settled by E-2698, which blocks this task. The plan's credential handling follows that outcome.
