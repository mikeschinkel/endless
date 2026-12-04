Build `endless doctor`: a command that looks at how a machine and its projects are set up *before* something fails, reports what is wrong, and separately suggests opt-in settings with the reason for each. It also folds in what `errors list`, `worktree check` and `jobs list` report today, so it is the one place to look when something feels off. Those commands stay.

What Mike has already settled (in the E-2258 brainstorm and in later sessions; details in Context and Notes):

- `endless doctor` reports problems only, ordered by severity first and scope second, and ends with a line pointing to `endless doctor --suggestions`.
- `--suggestions` lists opt-in settings that are unset, from the settings registry (E-2284), each with why you would want it. Declining means writing an explicit `"off"` at the setting's scope; doctor lets the user choose which file receives it when either file may hold the key.
- `--accept <check-id> --reason` records a problem the user chooses to live with, at the check's scope and tied to the specific condition found; it reappears if the condition changes. Accepted problems are counted, and listed with `--accepted`.
- Fixes come in three tiers: auto, confirm, advice only. `--fix` is user-only (ED-1617).
- Scopes: machine, current project, worktree, and `--all-projects` (every per-project check in each registered project plus cross-project checks; slowness is expected, hence the flag).
- Open faults and job health are folded in.
- Checks are registered by the feature that owns them, in Go, following the collect-then-validate pattern: `init()` only appends and cannot fail; `Initialize() error` validates, reached from `endless-go` startup. One registry per kind of thing. Go returns the results; Python renders them.
- `worktree check` becomes a thin alias for doctor's worktree scope and keeps its handoff contract (silent when clean, same exit codes).
- Checks Mike has handed to this task are listed in Notes: Claude hook drift, `.gitignore` entries, the `Endless-Task` trailer git hooks, credential presence tiers, and credential-profile clashes.

Success criteria Mike has stated: severity outranks nice-to-have in the output; an agent adding a setting or check cannot miss registering its doctor metadata; nothing repairs the user's global Claude config as a side effect of another command.

Out of scope: how users discover doctor exists (E-2286).

Start by reading Analysis: it holds ten open questions drafted on 2026-10-12, each with options, pros/cons and a recommendation, which Mike has not yet answered, plus facts about the existing code that need re-checking because much has landed since.
