# Plan: steer new work into plan tasks

## Approach

**One shared test for "has a plan".** Add a helper in `src/endless/task_cmd.py`
(beside `_require_plan_task_fields`) that holds the minimum plan length (128
characters after stripping whitespace) and refuses, NO-REPORT, a `todo` or
`bugfix` whose plan prose is missing or shorter. The refusal says nothing was
created or changed, and gives the minimum and the plan's length when one was
given. It leads with `--type plan --brief "<the brief>"` and names
`--plan-file <path> --complexity … --risk …` as the route for a filer who
already holds a plan.

**`task add`** (`cli.task_add`): calls the helper for `todo` and `bugfix`,
including when no `--type` is given (the default type stays `todo`, so a bare
`task add "<title>"` is refused). It applies to people and agents alike and
whatever `--status` is passed. The check runs in the CLI command, not in
`add_item`, so internal callers that create tasks on purpose without a plan
(`create_claimed_task_for_session`, epics) are unaffected. The triage job
files bugfixes with a plan through the CLI and must still pass.

**`--spawn` / `--no-spawn`**: `task add --type plan` requires exactly one of
them; neither, or both, is refused before anything is written. Both flags are
refused on any other type, as `--no-spawn` is today. `spawn_filed_plan_task`
runs only on `--spawn`.

**`task update`** (`update_plan` / `_plan_update_becomes`): refuses retyping
any task to `todo` or `bugfix` while its effective plan (stored, or given in the
same call) fails the helper. Writing non-empty plan prose shorter than the
minimum to a `todo` or `bugfix` is refused. Clearing the plan
(`--clear plan`, `--plan ''`) stays allowed.

**Guide** (`docs/guide/`):
- `tasks.md` "Adding tasks": lead with a plan-task example
  (`--type plan --brief … --spawn|--no-spawn`); every todo/bugfix example
  carries `--plan-file` and ratings; drop the bare `task add "Title here"`
  forms; state the rule and the 128-character minimum.
- `tasks.md` discovered-work step 4 and `index.md`'s quick reference: file the
  follow-up as a plan task with `--spawn|--no-spawn`, and tell the agent to ask
  the user whether to spawn it.
- `tasks.md` "Plan tasks" and `tasks/planning.md` "Filing a plan task": the
  flag is required; ask the user whether to spawn.
- `index.md`: rewrite "Filing without a plan is legitimate — the task simply
  parks" to say a todo or bugfix is filed with a plan, and unplanned work is
  filed as a plan task.
- `tasks.md` field table (`plan` row): note the minimum.

**CLI help**: `--type` help on `task add` no longer says "(default: todo)"
unqualified; `--no-spawn` help and new `--spawn` help say one is required for
`--type plan`.

**Hook text** (`internal/hookcmd/claude.go`): the main-checkout edit refusal
and the worktree guidance that say `endless task add "<title>"` then claim show
`task add "<title>" --plan-file <path> --complexity … --risk …` then claim, and
mention `--type plan --brief` for work that needs planning first.

**Tests**: extend `tests/test_plan_task.py` (or a new `tests/test_task_add_plan_gate.py`)
for each refusal and each pass; Go test for the hook text if one asserts it.
