Answers given by Mike while planning (session ES-1485):

- Q1 B: the logic lives in Go behind a thin Python wrapper (see E-1063, porting the CLI to Go). This puts `release.toml` handling next to `verify.toml`'s, and gives it direct use of `internal/gomod`.
- Commands: Mike objects to two commands the USER must run, not to commands an agent runs. So the agent's `prepare-release` writes and validates the task's file, and the user runs only `endless project release`. An earlier "two user commands" option was rejected.
- CHANGELOG dropped from this task (later task E-2696). The entry would have to land before the release runs, so a release that fails after the land leaves an unreleased version in the file.
- Q3 A: workflow dispatch is the only publisher for now; a tag-pushing publisher waits for a project that needs it.
- Which commit is released: rather than choosing between main's HEAD and the release task's land commit, Mike's rule is that landing refuses any task touching the release's module that isn't part of the release. Including a task is an approved plan item. Q8 A: the refusal runs from the freeze (claim) until the release is recorded. Mike expects release tasks to be short.
- Q5 A: a `release.published` event and a `releases` table, so "which version shipped this" and "last release of this module" are queries.
- Q6 B: hooks deferred to later task E-2697 until a project needs one.
- Q7: the description is free-form Markdown.
- Q9 B: credentials wait for E-2698. Mike's current setup (gh with token variables removed) is his alone and must not be built in.
- Q11 A: no project-level release file. Modules, kind, tag prefixes and Latest are derived; the CI gate and the workflow names are scalar keys in project config.json, with conventional defaults.
- Latest: GitHub marks each new release Latest by default; after a submodule release, the parent's most recent release is re-marked Latest.
- Multi-module order: no automatic blocked_by between module releases. `gomod release-check` already refuses a child whose required parent version is unpublished.
