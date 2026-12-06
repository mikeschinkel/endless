## Approach

### 1. Handoffs show `--db main` only in a self-dev project

`internal/templatecmd` injects two vars into every render in `renderNamed`, computed from the project root with `monitor.ProjectIsSelfDev`: `self_dev` (bool) and `db_main` (the string ` --db main` in a self-dev project, empty otherwise). They are set by the renderer, not by callers, so all three producers of handoff vars — `render_handoff` in `task_cmd.py`, the vars builder in `cli.py`, and `claimhandoffcmd` — get them without change.

Every handoff wrapper (`handoff/*.md.tmpl`) and the `_mechanics.tmpl` and `_close.tmpl` partials replace each literal ` --db main` with `{{.db_main}}`. The worktree sentence in `handoff_worktree` keeps "confirm with `pwd`. Don't edit the main checkout." for every project and adds the sandbox/`--db main` sentence only under `{{if .self_dev}}`.

The Python-built messages in `task_cmd.py` — `_do_handoff_message`'s claim line and the claim fallback text in the approve-send path — add `--db main` only when the task's project is self-dev.

### 2. Copies of handoff templates written into other projects get upgraded

A non-self-dev project holds committed copies of the embedded wrappers under `.endless/templates/handoff/`, written by `materializeIfMissing`, and `loadTemplate` prefers them over the embedded template. Endless keeps a list of the SHA-256 hash of every version of each embedded template it has shipped, seeded from the templates' git history and embedded in the binary.

- `loadTemplate` treats an on-disk `<name>.tmpl` whose hash is on that list as absent and renders the embedded template instead. This holds on both the CLI path and the in-process `Render` path used by the claim hook.
- The CLI `template render` path additionally overwrites such a copy with the current embedded content and commits that one file, the same way `commitMaterialized` commits a new copy. The in-process `Render` path still never writes.
- A copy whose hash is not on the list (a user edit) is still rendered as-is. A `.local.tmpl` is never read for upgrade or touched.
- A Go test fails when an embedded template's current content hash is missing from the list, so every template change must add its hash.

### 3. Shell helpers stop passing `--db`

`_endless_run` in `_SHELL_INIT_SNIPPET` drops `--db main` from both its `session cd --target worktree` lookup and the command it runs, and its comment is rewritten to match. `session use`, `session cd`, `session forget` and `session monitor` pin the main database themselves with `config.default_db_to_main()` (an explicit `--db` still wins), as `task verify` and `worktree land` already do. `errors list` (`eeh`) is unchanged and is not pinned.

### 4. Two new shell helpers

The snippet adds two functions in the existing style, each with its comment block, both routed through `_endless_run`:

- `ets` → `endless task show --all-fields -p "$@"`
- `eds` → `endless decision show "$@"`

The `shell-init` docstring's helper list names them. Inside a self-dev worktree they need `--db main|sandbox` like any other unpinned read; from a project directory or any single-database project they need no flag.

### 5. Guide

Guide passages that tell every reader to pass `--db main` are wrapped in the guide renderer's existing `self_dev` condition. Passages already scoped to self-dev worktrees stay as they are.

### 6. Task description

The description adds the two new helpers.
