Remove the legacy `.endless/worktrees/` root from the task-directory helpers once `endless migrate work --all` reports no directories remain under it on every machine that runs Endless.

- `internal/taskdir` and `src/endless/taskdir.py`: drop `LegacyRootName`/`LEGACY_ROOT_NAME`, `LegacyPath`, `IsLegacy` and the `worktrees` alternative in the path regex, so `Roots` returns `.endless/work/` alone.
- The hook's removal-guard regex, the justfile recipes and `register`'s `GITIGNORE_ENTRIES` stop naming `.endless/worktrees/` (an existing project's `.gitignore` keeps its line; nothing rewrites it).
- Remove `endless migrate work`, `endless errors clear-path` (its only caller) and `worktree in-use --ignore-pids` if nothing else uses them; keep the retype conversion, which `migrate work` also performs, by moving it to a verb of its own first.
- Update the guide's `migrate work` section and the tests that build legacy directories.
