## Approach

**Task type.** Add `release` to the Go enum in `internal/tasktype` (String, Label, Parse, All and the property methods), with a migration adding its `task_types` row so `VerifyIntegrity` passes. Put it in the implementation lane in `internal/taskstatus/transitions.go`, regenerating the lifecycle artifacts with `just lifecycle-index`. Add it everywhere Python enumerates types: the `--type` Choice lists on `task add` and `task update` in `cli.py`, and the per-type tables in `task_cmd.py` (search for `valid_types`, `_HANDOFF_TYPES`, `_FRAMING_SUFFICES_TYPES`). On the Go side, update the per-type switches in `claimhandoffcmd`, `taskrow` and `monitor` (search for the existing `Brainstorm`/`Epic` cases). Add a handoff template `internal/templatecmd/templates/handoff/release.md.tmpl` built from the shared partials; it doesn't name `endless project release` (E-2689 adds that). Take the next free enum id at implementation time, since E-2664 also adds a type.

**Relation.** Add `ships_in` to the relation vocabulary in `task_cmd.py` (`CANONICAL_DEP_TYPES`, `STORED_DEP_TYPES`, `RELATION_DISPLAY_ORDER`, `RELATION_LABELS`) with an inverse label for the release side. Introduce one list of gating relation types in Python and one in Go containing `blocks` and `ships_in`. Replace every hard-coded `'blocks'` gating check with it: search for `dep_type = 'blocks'`, `IN ('blocks','precedes')` and `["blocked_by"]`, covering `_live_blockers`/`_require_unblocked`, `task next`, `worktree land`, `autospawnjob` and `monitor`.

**Opt-in.** Add a `releases` opt-in key (`on|off|unset`) to project `config.json`, registered through an `internal/settings` provider, with a Python reader beside `project_minimizer_config` in `config.py`.

**Auto-join.** Add a helper, called from `task_add` after `add_item` returns (next to the existing `link_tasks` calls) and from `update_plan` when the phase moves to `now` or `urgent`. It runs only when the project's `releases` opt-in is on, the task is `todo` or `bugfix`, its phase is `now` or `urgent`, and it is not marked no-release. Here "open release" means a `release` task in a non-terminal status. "Frozen" means an open release that is claimed (`underway` or later); it's derived from status, not stored. Then:
- `--release E-NNNN` → link to that release, after checking it's an open `release` task in the same project.
- `--no-release` → set a new boolean task field and link nothing.
- exactly one unfrozen open release → link to it.
- none → create a root `release` task in phase `now`, titled "Next release", and link to it.
- several → refuse, naming them and the two flags.

For every frozen open release in the project, add an exclusion plan item "Excludes E-NNNN" to that release. When such an item is withdrawn, move the task's `ships_in` link to that release in the same operation. If the release that `task add` created is then left with no tasks, remove it. When a frozen release's session is live, message it through the existing `claude -p` relay in `internal/triagejob`. Print which release was joined or created, and any exclusion recorded.

**Guides and handoffs.** Add a `releases` template variable (resolved the same way as `report_gate`). Under it, the guides (`docs/guide/tasks.md`, `docs/guide/index.md`) and the contributing-task handoffs describe the `release` type, `ships_in`, auto-join, `--release`/`--no-release`, and freezing. Projects without the opt-in render none of it.
