# Planning material carried over from the E-2258 session (2026-10-12)

Everything below was drafted on 2026-10-12, before six weeks of other work landed (E-2284's settings registry and startup `initialize()` step among them). Mike has **not** answered these questions. Treat the recommendations as one session's proposals, not as settled. Re-check every code fact before relying on it.

## Terms
- **problem check**: a registered function that inspects one condition and reports a problem or nothing.
- **suggestion**: an unset setting that can be suggested, taken from E-2284's settings registry.
- **fault**: an open row in the `errors` table, which is what `errors list` shows.
- **condition fingerprint**: a short string a problem check returns that identifies the specific condition found, e.g. `main_sync on, no upstream for main`. An acceptance is tied to this string.

## Open questions (unanswered)

### Q1. What severity scale do doctor problems use?
Faults already use `faults.Severity` (`warning`, `error`, with `Rank()`).
- **a. Reuse `faults.Severity`.** Pros: folded-in faults keep their severity without mapping; one scale across Endless. Cons: none.
- **b. Three levels: error, warning, info.** Pros: can show facts that aren't wrong. Cons: "info" overlaps with suggestions; faults have no info level, so the scales differ. (Note: the E-2723 notes ask for credential-profile overlaps reported "as information naming the winner", which bears on this.)
- Recommendation: a. Revisit given the E-2723 note.

### Q2. How do open faults appear in doctor?
- **a. One summary line: count per severity, pointing to `errors list`.** Pros: short output. Cons: can't tell which kinds are open without a second command.
- **b. Each open fault is its own problem.** Pros: everything in one place. Cons: a burst of the same fault floods the output.
- **c. One problem per fault code, with count and latest occurrence.** Pros: shows which kinds are open, output stays short. Cons: individual detail still needs `errors list --detail`.
- Recommendation: c.

### Q3. Which job states count as problems?
`jobs list` has `failing` (consecutive failures > 0), `unregistered`, `running`, plus a "suppressed" line. Nothing detects a job that has stopped running.
- **a. `failing`, `unregistered` and suppressed.** Pros: existing states only. Cons: misses "no job runs at all" (monitor not running), the likeliest newcomer problem.
- **b. a, plus overdue: next due passed by more than 3 intervals.** Pros: catches a stopped runner. Cons: a machine that was asleep shows jobs overdue until the runner catches up.
- Recommendation: b.

### Q4. Inside a worktree, does plain `endless doctor` include the worktree checks?
- **a. Yes, automatically.** Pros: one command shows everything about where you are. Cons: uncommitted changes are normal mid-task, so doctor reports an error for most of a task's life.
- **b. No; only with `--worktree`, which is what `worktree check` runs.** Pros: plain doctor stays about setup. Cons: running doctor in a broken worktree doesn't mention it.
- Recommendation: b.

### Q5. Where is an acceptance stored (check ID + fingerprint + reason)?
- **a. In the config file at the check's scope, under `doctor.accepted`.** Pros: same place as a declined setting. Cons: config files hold records with reasons, not just settings; E-2284's allowlist/reflection test must treat the key specially.
- **b. As events in the project's ledger.** Pros: durable, with who and when. Cons: no machine-level ledger, so machine-scope acceptances need a second place.
- **c. Dedicated files: `.endless/doctor.json` and `~/.config/endless/doctor.json`.** Pros: config stays config; same scope split as a. Cons: a new file type to commit and document.
- Recommendation: c.

### Q6. How does `--fix` handle the confirm tier?
- **a. `--fix` applies auto-tier fixes, then prompts per confirm-tier fix.** Pros: one command. Cons: needs a terminal.
- **b. `--fix` applies only auto-tier; confirm-tier needs `--fix <check-id>`.** Pros: no prompts, scriptable; naming the check is the confirmation. Cons: two steps for confirm-tier fixes.
- Recommendation: b.

### Q7. How does a user decline a suggestion (choosing which file gets the "off")?
- **a. `endless doctor --decline <setting> [--machine | --project]`.** Pros: found where the suggestion is shown. Cons: a second write path for settings.
- **b. `endless set <key>=off [--machine]`; doctor prints the exact command.** Pros: one write path, validated against the registry. Cons: `set` needs a `--machine` flag if it lacks one.
- Recommendation: b. Check what E-2284 actually shipped for `endless set`.

### Q8. Does the Claude hook drift check wait for E-2305?
E-2305 decides whether the expected hook set is a list of event names or a structure with matchers.
- **a. Block on E-2305.** Pros: built once, final shape. Cons: all of doctor waits.
- **b. Build against event names now; adjust after E-2305.** Pros: no delay; names-only catches the missing-StopFailure case. Cons: rewrite if E-2305 chooses matchers.
- **c. Ship without the drift check; add it later.** Pros: no delay, no rewrite. Cons: the drift that motivated folding E-1398 in stays undetected.
- Recommendation: b. Check E-2305's status first; it may be decided by now.

### Q9. Which problem checks ship in this task?
Since this was drafted, Notes added checks from E-2375, E-2490, E-2698 and E-2723, so the catalog is larger.
- **a. Everything** (machine, project, faults, jobs, worktree, cross-project, plus the Notes checks). Pros: complete on landing. Cons: largest task, lands later.
- **b. Core now (machine, project, faults, jobs, worktree); cross-project and some Notes checks in follow-ups.** Pros: lands sooner. Cons: gaps until the follow-ups.
- Recommendation (2026-10-12): a. Re-weigh given the larger catalog; splitting into an epic of check-group tasks may now fit better.

### Q10. What are doctor's checks called?
Config already has `checks` (hook gate switches such as `checks.task_required`).
- **a. "Check", IDs under a `doctor.` prefix.** Pros: matches the task title. Cons: "checks" means two unrelated things.
- **b. "Diagnostic".** Pros: no clash. Cons: none.
- **c. Keep "check"; rename config `checks` (e.g. `gates`) in E-2303.** Pros: "check" goes to the more general idea. Cons: config files change again.
- Recommendation: b.

## Proposed defaults (drafted without asking; Mike has not seen-agreed them)
- The doctor registry's `Initialize()` joins the startup step E-2284 added, after settings, and resolves settings' optional precondition-check references there.
- Exit codes: 0 with no error-severity problems, 1 with at least one, 2 for errors and bad usage (today's `worktree check` contract).
- All five worktree checks are error severity, so `worktree check` keeps failing on exactly what it fails on today.
- `worktree check` runs `endless-go doctor --worktree` and prints its text; silent when clean.
- Python checks only that `endless-go` is on PATH before calling Go, and reports that one problem itself.
- The startup hook drift check records a fault, deduplicated while one is open (hook stderr is invisible); doctor also runs the check directly.
- `--all-projects` uses a new project enumeration that includes projects whose directory is missing.
- No acceptance for worktree checks: they describe work in progress, not setup.

## Code facts as of 2026-10-12 (re-verify; paths may have moved)
- **`worktree check`**: Python Click command (`src/endless/cli.py`, `check_worktree()` in `src/endless/worktree_cmd.py`) shells to `endless-go session-query worktree-anomalies --worktree-path <wt> --project-root <root>`, relays stdout and its exit code. Go: `runWorktreeAnomalies` in `internal/sessionquerycmd/session_query.go` → `monitor.WorktreeAnomaliesAt` in `internal/monitor/worktree_anomalies.go`. Five `AnomalyKind`s: `uncommitted` (ignores `AutoManagedStatusGlobs`: ledger and verbs.jsonl), `detached-head`, `branch-mismatch` (vs `.endless/worktree.json`), `prunable` (only with a project root), `base-rewritten` (only in this path, not in the DB-keyed `WorktreeAnomalies` used by `session status`). Each probe is best-effort. Output: nothing when clean, else `<kind-slug>: <detail>` lines. Exit 0 clean, 1 anomalies, 2 error. Callers: the handoff template `internal/templatecmd/templates/handoff/_close.tmpl`, and `session status` (◆ marker) shares the core. Only shared code with `landgate.Check` is `internal/baserewrite`; landgate returns a `Verdict`, not an `AnomalyKind`.
- **`errors list`**: Python wrapper in `src/endless/jobs_cmd.py` → Go `runList` in `internal/errorscmd/errors.go`. Reads the `errors` table via `faults.List` (`internal/faults/read.go`), plus unindexed `errors.jsonl` entries. State is cleared or not (`cleared_at`, `cleared_by`); no acknowledged state. Severity: `faults.Severity` (`internal/faults/codes.go`), fixed per catalog code (`WARN-NNNN`/`ERR-NNNN`). `faults.Open` returns an `Overview` with counts per severity and `Max`.
- **`jobs list`**: Go `runList` in `internal/jobscmd/jobs.go`, data from `jobs.Statuses()` (`internal/jobs/status.go`). Health is one STATE word from `state()`: `unregistered`, `running`, `failing` (`FailCount > 0`, consecutive), else `ok`. `LastOkAt` and `LastError` exist but aren't printed. No staleness or overdue check.
- **Severity-like types**: `faults.Severity` (warning, error); `refusal.Class` in `internal/refusal/refusal.go` (no-report, report, report-if, fault, warn, info) — reporting classes, not severities; `gatekind.GateKind` and `monitor.AnomalyKind` have no severity.
- **Project enumeration**: `monitor.ActiveProjects()` (`internal/monitor/doc_mirrors.go`) returns ID and resolved root for active projects and silently skips a missing directory. `autospawnjob.registeredProjects` is a private variant. `monitor.RepairProjectPaths` normalizes paths and merges duplicates but doesn't handle missing directories. Nothing reports a missing project directory.
- **Claude hook setup**: `setup_claude_hook`, `_has_endless_hook`, `_repair_hook_async_flags`, `_repair_missing_hook_events`, `remove_claude_hook` in `src/endless/setup.py`.
- **Config term**: what the config README called "layered" is now "overlayed" (ED-1620; rename carried by E-2303).
