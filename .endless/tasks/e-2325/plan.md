# Give research and brainstorm tasks an empty-repo directory

## Approach

### 1. One task-directory root, behind one helper per language

Every task directory lives at `.endless/work/e-NNNN/`. A single path helper in Go (in `internal/monitor`, next to `WorktreePathForTask`) and one in Python (in `src/endless/config.py` or `project_path.py`) build a task directory's path, recognise a path as being inside one, and extract its task id. Every hard-coded `.endless/worktrees` in Go, Python and the justfile goes through them (search: `grep -rn '\.endless/worktrees'` over `internal`, `src`, `justfile`). Until the migration is finished the helpers also recognise the old root `.endless/worktrees/` for existing directories; new directories are only ever created under `.endless/work/`. Removing the old root is a follow-up task, filed at land.

`register`'s `GITIGNORE_ENTRIES` and this repo's `.gitignore` add `.endless/work/`.

### 2. A new isolation value: `empty-repo`

`internal/tasktype` gains `IsolationEmptyRepo = "empty-repo"`; research and brainstorm declare it (table, `schema.sql`/`seeds.sql`, a migration for the `task_types.isolation` column). Plan, epic, todo, bugfix and release keep `project-worktree`.

`create_task_worktree` (and its isolation check `_require_project_worktree_isolation`) dispatch on the type's isolation. For `empty-repo` claim (and spawn/prime) creates the directory, runs `git init` in it (no commit, no branch), writes `.endless/worktree.json` with `kind: empty-repo`, `.endless/tmp/`, a `.gitignore` covering `.endless/`, and copies the project's committed `.claude/` files into it. It skips the plan-mirror check, orphan-branch handling, `git worktree add`, lefthook, sandbox provisioning and reset, worktree extensions (`go.work`), the project's `post-worktree-create` hook and the unlanded-cache warm.

### 3. Identity, gates and database routing read the directory's kind

Code that must tell a project worktree from an empty repo reads `kind` from `.endless/worktree.json` (`FindWorktreeRoot` already walks to it), never infers it from git or the path:

- the hook's `isInMainCheckout` / `commitRunsOnMain` no longer treat an empty repo (git-dir == common-dir) as main; `enforceWorktreeGate` accepts it;
- in a self-dev project the `--db` gate (Python `apply_db_choice`/`gated_worktree_root`, Go `selfDevProjectRoot`/`sandboxConfigDirForCwd`) applies only in a project worktree; inside an empty repo `endless` commands use the main database with no `--db`, and `--db sandbox` is refused because there is no sandbox;
- the removal guard covers both roots and both kinds.

### 4. Settled, unsettled, reaping, show, clear and keep for an empty repo

An empty repo's **counted content** is every file in it except Endless's own (`.endless/worktree.json`, `.endless/worktree.lock`, `.gitignore`); `.endless/tmp/` counts. An empty repo is unsettled while it holds counted content, settled otherwise. This is computed for empty repos by listing files, not by `git status` or the unlanded cache, and the unlanded-cache refresh skips them.

- `session status` / `session monitor` show `◆` (not dimmed) for an unsettled empty repo and a blank, dimmable mark for a settled one.
- `task unsettled E-NNNN` lists the counted files.
- The reaper removes an empty repo once its task is terminal, no session is in it, and it is settled; it removes it with a plain directory removal, not `git worktree remove`.
- `worktree list`, `show`, `check`, `for-task` and `drop` find directories by listing each root, so empty repos appear; `drop` removes an empty repo without `git worktree remove`.
- **`worktree clear E-NNNN`** (new, user-only: the hook refuses it for agents, like `drop`) deletes the counted content and leaves the directory for the reaper.
- **`worktree keep E-NNNN`** (new, agents may run it) copies the counted content to `.endless/tasks/e-NNNN/keep/` on the default branch, commits it through the same auto-commit path the ledger uses, then clears what it copied.
- Both refuse on a project worktree.
- The research and brainstorm handoff templates (`internal/templatecmd/templates/handoff/research.md.tmpl`, `brainstorm.md.tmpl`) tell the session to delete each file in its directory whose content it has persisted elsewhere (for example an outcome draft after loading it).

### 5. Migration: `endless migrate work`

A new command group `endless migrate`, with `work`:

- `endless migrate work --all` moves every task directory under `.endless/worktrees/` that has no live session to `.endless/work/`: `git worktree move` for project worktrees (rewrites both git pointers); deletes the moved worktree's `.venv` so `uv` rebuilds it; moves the task's sessions' Claude Code transcript files to the folder Claude Code uses for the new path so `claude --resume` finds them; clears open faults whose fingerprints hold the old path. For each directory that does have a live session it messages that session (through `sessionmsg`) telling it to ask the user to exit Claude and run `cd "$(endless migrate work)" && endless session resume`.
- `endless migrate work` with no arguments, run from inside an old-root directory, refuses while a Claude process is running there; otherwise it migrates that one directory and prints its new path (and only that on stdout).
- It also converts a directory whose kind no longer matches its task's type (see 6). It never deletes a task directory: a replaced directory is moved aside under `.endless/work/retired/` and the reaper removes it.
- It is idempotent: a directory already in `.endless/work/` with the right kind is left alone, and `--all` reports how many old-root directories remain.

No ledger event is written: nothing in the database or ledger stores a task directory's path.

### 6. Retyping across isolation values

`task update --type` on a task whose directory exists and whose new type declares a different isolation records the new type immediately and says that the directory is converted by `endless migrate work`, run after exiting Claude, then `endless session resume`. `migrate work` refuses to replace an unsettled directory (a project worktree with uncommitted or unlanded work, or an empty repo with counted content). A project worktree created this way branches from the task's base as a claim would.

### 7. Docs

`docs/guide` (orchestration, index, reference) and justfile recipes name `.endless/work/`, describe the empty repo, `worktree keep`/`clear`, and `migrate work`.

### Follow-ups filed at land

- Remove recognition of `.endless/worktrees/` once `migrate work --all` reports none left.
- A note on E-2326: kept prototypes and tools go to `.endless/tasks/e-NNNN/keep/` through `worktree keep`, not `.endless/prototypes/` or `.endless/tools/`.
