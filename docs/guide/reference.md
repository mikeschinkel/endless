# Reference: Projects, SQL, Snapshots, Tmux, Layout

Lookup material — not part of the day-to-day session loop, but useful when you need it.

---

## Projects

Endless tracks multiple projects from a single global DB. Every project is a registered directory.

```bash
endless project list                           # all registered projects
endless project info                           # registration card for the current project
endless project info <name>                    # for a named project
endless project status                         # the project's open urgent/now/next tasks
endless project status <name>                  # for a named project
endless project monitor                        # the same lists, live, until Ctrl-C
endless project monitor <name> --tmux          # a monitor window for <name> in Endless's console
```

`project info` is the registration card — metadata, notes, dependencies.
`project status` lists the project's open tasks: urgent ones, then epics in
now/next, then every other now/next task. `project monitor` is the live version
of the same lists, the project-scoped counterpart to `endless session monitor`.

### Registering a project

Most repos are already registered. If you `cd` into one and Endless errors with "no project for this cwd", register it:

```bash
endless project register                       # register current directory
endless project register --name <custom-name>  # with an explicit name
```

After registering, `endless project list` should show the project and `endless project info` should work from inside the repo.

A project is a git repo, identified by its root commit. `register` records that identity in `.endless/config.json`, so it refuses a directory that is not a repo or has no commits yet. It also refuses a second clone or a fork of a project this machine already has registered: for parallel work, use a worktree of the registered checkout (`endless task claim` creates one). A checkout whose registered original no longer exists is a move, and takes the project over, tasks and all. A name another registered project already holds is refused as well; pick another with `--name`.

---

## SQL queries

`endless sql` runs SQL against the Endless DB. Read-only by default.

```bash
endless sql "SELECT COUNT(*) FROM live_tasks WHERE status='unverified'"
endless sql "SELECT id, title FROM live_tasks WHERE phase='now' AND status='ready' LIMIT 10"
endless sql "SELECT * FROM live_tasks WHERE id = 1248" --tsv
```

**Query the `live_*` view, not the table.** Removing one of these entities
keeps its row — that is how its id is prevented from ever being re-minted — so
the raw table includes removed work and any count off it is wrong. Read the raw
table only when you specifically want the removed rows too.

| View | Table | Hides |
|------|-------|-------|
| `live_tasks` | `tasks` | `removed = 1` |
| `live_decisions` | `decisions` | `removed = 1` |
| `live_projects` | `projects` | `status` of `ignored` or `forgotten` |

Each view is the same columns as its table, filtered. `live_projects` filters
on status rather than a flag because an ignored row is doing a job that
requires it to be found: it marks a directory, and its subtree, as not a
project, and the walk that resolves a directory to its project has to reach it
to stop there.

### Flags

```bash
endless sql "SELECT ..." --tsv          # tab-separated, no header — pipeable
endless sql "DELETE FROM ..." --write   # required for mutations (UPDATE/INSERT/DELETE/PRAGMA)
```

By default only `SELECT`, `WITH`, and `EXPLAIN` are accepted. **Confirm with your user before running `--write`.** Don't run destructive statements unilaterally.

### Why this exists

Agents instinctively reach for `sqlite3` against speculative paths under `.endless/`. SQLite silently *creates* the file at any path you give it, leaving ghost DBs. `endless sql` resolves the actual DB path internally. **Never invoke `sqlite3` with a guessed path** — use `endless sql`.

### Schema discovery

```bash
endless sql "SELECT name FROM sqlite_master WHERE type='table'"
endless sql "SELECT name FROM pragma_table_info('tasks') ORDER BY cid" --tsv
```

### When to use `task list --json` instead

For straightforward task queries, prefer `endless task list --agent --status <...>` — it's purpose-built for agent consumption and respects business logic (e.g., `unverified` vs `confirmed` for blocking). Reach for `sql` when you need a count/aggregate or a join the CLI doesn't expose.

---

## Endless's tmux servers (`endless start`)

```bash
endless start                   # alias of `endless tmux start`
endless tmux start --no-restore # without recreating the task windows
endless stop tasks              # alias of `endless tmux stop tasks`
endless stop console
endless stop all                # also `endless stop --all`
```

Endless runs on two tmux servers of its own, never on your default server,
which stays yours:

- **console** — socket `endless-console`, session `console`: one window per
  project monitor (the monitor above a shell), named for the project.
- **task-session server** — socket `endless-tasks`, session `tasks`: where
  task sessions live. Every spawned window — `task spawn`, `task claim`'s
  window, auto-spawn, `task prime` — opens here, from inside tmux or not, and
  only here: while it is not running, each of them refuses ("Endless isn't
  running. Run `endless start`") and creates nothing. `--tmux-session` names
  a session on this server. Only `endless start` starts either server.
  `session goto`, `session back` and `session resume --new-window` reach it
  the same way, from the console or any shell: goto selects the target's
  window here and says how to attach when no terminal is; `session resume`
  itself runs only in one of its panes.

`start` starts whichever is not running and opens a terminal window attached
to each. A console it starts opens with a monitor window for the project
enclosing the working directory, or a shell outside a project. Running it
again reuses what is running and opens both terminal windows again.

Every Endless command reaches these servers by full socket path
(`tmux -S /tmp/endless-<uid>/endless-tasks`), never by `-L` name, so no
environment variable can point two shells at two different servers. The
directory is created 0700; Endless refuses one it does not own or that others
can write.

**Restoring task windows.** While the task-session server runs, Endless keeps
a record of which task windows are open, in tab order, rewritten when they or
their order change. When `start` finds the server gone — killed, crashed,
rebooted — it recreates each recorded window that is not open, puts the task
windows back in recorded order, and resumes Claude in the recreated ones, as
`session resume --tmux-session` would. A window closed before the server went
away is not recreated; neither is a plain shell window.

**Stopping.** `stop tasks` refuses while any session on the task-session
server is working, and lists them; `--force` skips that. Otherwise it types
`/exit` into each Claude there, so each quits through its own exit path and is
recorded as ended, waits for all of them (`--timeout`, default 30s), and stops
the server. Any still running at the timeout are listed and the server is left
running, unless `--force`. Closing windows during the stop does not rewrite the
record, so the next `start` restores the windows open when the stop began.
`stop console` stops the console, which holds only monitors and shells. `stop
all` stops the task-session server first, and leaves the console running when
that refuses or leaves its server running. A server that is not running is
reported as already stopped.

**Settings**, all in `~/.config/endless/config.json` (never a project's):
`tmux.socket_dir`, `tmux.console_server`, `tmux.tasks_server`,
`tmux.tasks_session`, and `tmux.terminal` — the command that opens a terminal,
with `{cmd}` where the attach command goes, e.g. `"ghostty -e {cmd}"` or
`"wezterm start -- {cmd}"`. Without one, Endless detects Ghostty, WezTerm,
kitty, Terminal.app and iTerm2; when it can detect nothing it opens the
platform's default terminal — Terminal.app on macOS, and on Linux (WSL
included) `xdg-terminal-exec` or `x-terminal-emulator` when on PATH — and only
with none of those prints the two attach commands instead.
`endless-go settings list` names each key's kind and default. A value of the
wrong shape is refused when a server is started or addressed: the socket
directory must be absolute or under `~`; the server and session names may not
hold `/`, whitespace, `:` or `.`; the terminal must contain `{cmd}`; and a
socket path longer than tmux accepts (103 bytes on macOS) is refused.

`endless project monitor <name> --tmux` adds a window for that project to the
console — another one each run — and opens a terminal onto it when none is
attached. It refuses when the console is not running: only `endless start`
starts Endless's servers.

## Tmux integration

Endless ships a tmux integration that puts the active task ID, project, and status on a second status row, plus popup menus for common actions.

```bash
endless tmux apply              # configure the running tmux server (ephemeral)
endless tmux status-line        # the runtime printer tmux calls per refresh
endless tmux task               # the task ID on that row — alias of `endless task id`
```

After `apply`, your tmux session shows a second status row like `[E-NNNN] · <project> · underway`.

**This feature is evolving fast.** Menus, hotkeys, layout, permanent install, and theming are all in flight. **Don't memorize the UI** — run `endless tmux --help` for the currently shipping verbs and trust the help over any doc more than a few days old.

`endless tmux apply` configures the running tmux server *ephemerally* — the configuration survives until tmux restarts.

---

## Background jobs

Endless runs background work through a **fire-once runner**: when invoked it executes any *due* jobs and exits. There is no daemon and no timer inside the runner — repetition lives in whatever triggers it. Today the session monitor fires it on each refresh; a long-running daemon will fire it on events later.

```bash
endless jobs list             # registered jobs: cadence, next due, runs, failures, last note
endless jobs run              # fire the runner once, now
endless jobs retry <name>     # clear a job's backoff and make it due immediately
```

Many session monitors may fire the runner at the same moment. Exactly one of them runs any given due job, arbitrated by a compare-and-set lease in the database. That lease is time-boxed rather than held as a lock, so a process that dies mid-run needs no cleanup — its claim simply lapses. The trade-off is that a job which *outruns* its lease can be re-entered, so **every job must be idempotent**.

A job that fails is rescheduled rather than abandoned. Jobs that declare a backoff cap push their next attempt exponentially further out as failures accumulate, so a persistently broken job decays toward that cap instead of retrying at full rate forever. Fixing the cause does not mean waiting the backoff out — `endless jobs retry <name>` makes it due again immediately.

A job can end a run successfully without doing its work — nothing was due for it to act on. The **NOTE** column in `jobs list` says what the last run did and why; it is replaced every run, so it never describes an older one. A skip is not a failure and does not back off.

The runner itself knows nothing job-specific — jobs register themselves with it. Today they are the auto-spawn and prime selectors below, the rater (which proposes complexity and risk for `submitted` tasks nobody rated — see **Ratings** in `endless guide tasks`), the hourly database backup, the document-mirror sweep, the unlanded-branch cache, main sync, and the minimizer's autoresearch tick.

### Opt-in settings

The opt-ins below — `auto_spawn.enabled`, `prime.enabled`, `main_sync.enabled`, `fault_triage.enabled`, and every key under `checks` — take one of three values: `"on"`, `"off"` or `"unset"`. A missing key is unset, and an unset opt-in takes its default (off for the four jobs). `"off"` is an explicit decline, which `endless doctor` will not suggest again; `"unset"` is what it may suggest. The old JSON `true` / `false` is refused with the file, the key and the value to write instead; `endless-go settings migrate [FILE...]` rewrites them in place (with no FILE: the user config and the current project's).

`git_hooks.report` is an opt-in too, `on` by default: whether a repo whose task-branch commits will not get the `Endless-Task` trailer is reported. Its partner `git_hooks.lefthook_file` is `local` (the default) or `committed`: where `project init` adds Endless's lefthook commands. Both may live in either config file. See **The `Endless-Task` trailer** in `endless guide orchestration`.

`endless project set main_sync.enabled=on` (or `<name>.main_sync.enabled=on` from anywhere) writes one into the project's own config. `endless-go settings list` shows every registered key with its effective value and the file it came from; `--json` is the export the Python CLI reads, and `--metadata` lists the keys without reading any config file.

### Auto-spawn

The `auto-spawn` job starts a Claude session, unasked, on a task that is safe to work without an explicit spawn. It is **off until a project opts in**, in that project's own `.endless/config.json`:

```json
{ "auto_spawn": { "enabled": "on", "cap": 3 } }
```

A task is picked only when it is `ready` (human-approved), rated **low** complexity and **low** risk, in phase `now` or `urgent`, of type `todo` or `bugfix`, unblocked, planned with no open question, and never claimed by any session. Each due run spawns **at most one** task — `urgent` before `now`, oldest first — so the interval is the rate limit. A project with `cap` auto-spawned tasks still underway or unverified gets nothing more until one settles.

The window opens detached, so it never takes your focus, in the `tasks` session of Endless's task-session server, where every spawned window opens. With no terminal attached to that session the run skips — a client attached only to the console does not count, since it would not show the window — so auto-spawn pauses while you are away. Fault triage starts its sessions under the same rule. Two user-level settings in `~/.config/endless/config.json` tune it: `auto_spawn.interval` (default `5m`) and `auto_spawn.placement` (where the window's tab lands: `last`, the default, or `first`, `left`, `right` — the positions `task spawn --to-*` takes). `endless jobs list` shows why the last run did or did not spawn — `no project has opted in`, `nothing eligible`, `every opted-in project is at its cap`, `no tmux client is attached`, `Endless isn't running`, or `spawned E-N`.

### Prime

The `prime` job starts a task's session **before it is needed** (see **Primed sessions** in `endless guide orchestration`). Attaching a plan to a task — the move from `unplanned` to `submitted`, at `task add` or `task update` — asks for one; the job picks it up on its next due run. Like auto-spawn it is **off until a project opts in**:

```json
{ "prime": { "enabled": "on", "cap": 3 } }
```

A task is primed only when its plan was attached and it still has one, it is `submitted` or `ready`, in phase `now` or `urgent`, unblocked, with no open question, and no session has ever bound to it. Each due run primes **at most one**, `urgent` first. `cap` counts live sessions on tasks nobody has started yet — reading in or primed — because each is a live process and a tmux window. The cadence and tmux target are auto-spawn's `interval` and `target`. `endless jobs list` notes `no project has opted in`, `nothing to prime`, `every opted-in project is at its prime cap`, or `primed E-N`.

### Main sync

The `main-sync` job keeps a project's default branch in step with its upstream, so that integrating a commit made elsewhere stays a fast-forward instead of a rewrite of hundreds of unpushed commits. It is **off until a project opts in**, in that project's own `.endless/config.json`:

```json
{ "main_sync": { "enabled": "on" } }
```

Each run fetches main's upstream, then: if only the remote moved, `git merge --ff-only`; if only main moved, `git push` (never forced); if **both** moved, it changes nothing and records `ERR-0030`, naming each side's count and both ways out — merging costs one merge commit, rebasing makes every open task branch `git rebase main` before it can land. Which one is your call. It never runs `git pull`, so `pull.rebase` and `pull.ff` have no effect on it. It acts only on the main checkout, and only while that checkout has the default branch checked out. A failed fetch or push is recorded and backs off.

It also watches for main being **rewritten** under open task branches (a `git pull` with `pull.rebase` does it), and records `WARN-0031` naming each branch that still carries the old copies, because land will refuse each one until it runs `git rebase main`. The warning says when each branch diverged and clears itself once nothing is stranded; finished tasks' leftover branches are named only in the job's note in `endless jobs list`. `endless worktree check` reports the same for the worktree you are in. `main_sync.interval` in `~/.config/endless/config.json` sets the cadence (default `5m`); `endless jobs list` notes what each project's last run did.

---

### Fault triage

The `fault-triage` job routes each new error to a session that fixes it. It is **off until a project opts in**:

```json
{ "fault_triage": { "enabled": "on" } }
```

Only errors first seen after the opt-in are routed. An error raised by a **live session** is messaged to it once it is idle — *we think error N is yours* — and the session answers `endless errors accept N` or `endless errors decline N --reason "..."`. One raised by an **ended session** whose transcript exists resumes it in an unfocused window with that message. Anything else — no session, a decline, no answer, a message that could not be delivered — is **filed as a bugfix task and spawned**, one task per fingerprint; an error raised by a fix session is recorded on its fix task, never spawned. Resumes and spawns are **one outstanding at a time**; messages are not throttled. `endless errors escalate N` routes now without waiting for idle; `endless session goto --error-fix N` goes to the session that accepted it, and `errors list` marks accepted errors `✓`. `fault_triage.interval` (user config, default `1m`) sets the cadence. Delivery needs Claude Code's cross-session `SendMessage` (verified on 2.1.293). See `docs/errors.md`, "Routing an error to a session that fixes it".

## Errors

Anything that goes wrong in the background is recorded as a classified, clearable **error** with a stable code whose prefix states its severity: `WARN-NNNN` is degraded-but-working, `ERR-NNNN` is something you asked for that did not happen. `session status` and `session monitor` append a trailing **fault row** whenever uncleared errors exist — the most severe wins, and `error` outranks `warning`.

```bash
endless errors list                    # open errors, this project  (shell helper: eeh)
endless errors list --all              # include cleared ones (history)
endless errors show N                  # ONE error in full, with its remedy
endless errors show N --detail         # and every occurrence's full capture
endless errors clear                   # mark every open error cleared
endless errors clear N                 # dismiss just one
endless errors codes                   # the documented catalog
endless errors raise                   # record a SYNTHETIC fault, to see the surface work
```

**`list` lists; `show` shows one.** The listing gives each incident a line and truncates its summary to the width available; `errors show <id>` prints that one incident whole, followed by **what to do about it** — the `docs/errors.md` "What to do" paragraph for that code, printed by the command rather than left for you to go and find. Until then the only action either surface named was `clear`, which dismisses a message and changes nothing about the failure. `errors show` with no id is a usage error naming `list` — `show` means "one item, in detail" everywhere else in the CLI, and this was the one place it did not.

Each error also records **who raised it**: `list` shows the latest raiser in a `BY` column — `ES-<n> (E-<n>)` for a session and its task, `E-<n>` with no session, `-` when unknown — with `+N` when N others raised it too, and `show` prints a "Raised by" line for each. A session is recorded only when an agent ran the command; one you type in your own shell names none. See `docs/errors.md`, "Who raised an error".

The listing fits itself to your terminal instead of wrapping: the summary takes every column left over, and whole columns — SOURCE, then LAST SEEN, then PROJECT, then STATUS, then COUNT — drop out as the window narrows. The id, the code and a summary never drop. Piped or redirected output is never truncated at all, so a script gets the data rather than a picture of a table.

**Which project's errors.** One database holds every project on the machine, so `list` and `clear` cover the project enclosing your working directory. `--project <name>` picks another; `--all-projects` covers the machine and adds a PROJECT column. On `clear` the same flags decide what a no-id "clear everything" reaches, so dismissing what you were just shown cannot acknowledge another project's incidents; naming ids overrides the scope, since you named them.

Every scope also carries the errors that belong to **no** project — the job runner unable to open the database, the status bar unable to resolve a pane. Those are the machine's failures, and a scoped view that hid them would leave them visible nowhere. They show a `—` in the PROJECT column. Run outside any registered project and both verbs cover everything.

**A listing always says what it counted**, the empty case included: `no errors in endless — 2 elsewhere (endless errors list --all-projects)`. `errors show` used to print a bare `no errors` from inside one project while the fault row simultaneously reported `1 error, 1 warning` from another — two surfaces disagreeing about whether anything was wrong. The listing stays scoped; it just stops saying "nothing" when it means "nothing here".

The fault row follows the same rule: `project status` / `project monitor` count their own project plus the unattributed ones, while `session status` / `session monitor` stay machine-wide — they render every live session on the box, whatever project each is in.

**Failures that clear on their own are not errors on first sight.** A refused tmux connection, an unreachable remote and a turn ending on an `overloaded`, `rate_limit`, `server_error` or `unknown` API error are *transient*: logged, and raised as an error only once they keep happening with no success between (three or four in a row, per source). A reply cut off at `max_output_tokens`, and authentication or billing errors, are still errors at once. When the provider's own status page confirms the cause — GitHub's Git Operations during a failed fetch or push to `github.com`, Anthropic's Claude API during a failed turn — Endless opens an **outage** instead: one calm line under the fault row, `Outage[GitHub]: Degraded for 4 hrs 59 min; polling every 1 min`, an **Outages** heading at the top of `errors list` (`--all` adds closed ones), and a line in each agent turn's context. An outage has no code and needs no clearing: the `outage-check` job polls the status page once a minute while one is open, and closes it when the provider reports the component operational. See `docs/errors.md`, "Transient failures and outages".

**Seeing it work without waiting for a failure.** `errors raise` records a real incident carrying a synthetic code (WARN-0006 warning / ERR-0007 error), through the same path a genuine fault takes — same upsert, same fingerprinting, same detail line. It exists because the one view whose job is reporting trouble was otherwise the hardest view to inspect.

```bash
endless errors raise --severity error   # exercise the red styling and max-severity precedence
endless errors raise --repeat 4         # one incident, four occurrences
endless session status                  # the fault row, at your terminal's real width
endless errors clear <id>               # put it back
```

**Which database the error record lives in.** Inside a self-dev worktree, every `errors` and `jobs` verb **requires an explicit `--db main|sandbox`** and refuses without one. They are not pinned to a database on your behalf: the fault row reads main, a worktree's own routing points at its sandbox, and silently choosing either one for you is exactly how `errors clear` ends up dismissing incidents in the wrong record.

```bash
endless errors list --db main       # the record the session-status fault row counts
endless errors list --db sandbox    # this worktree's throwaway copy
```

Outside a worktree there is only one database and no flag is needed. `endless-go session-status` takes `--cols N`, which renders the fault row at any width without resizing anything.

The fault row is one line: an inverted **chip** on the left, then text, then `Run eeh` right-aligned. What the chip holds depends on how much is wrong:

```
[ WARN-0004 ] job scheduling row could not be created       Run eeh
[ ✕2 ⚠1 ] ERR-0002 ERR-0011 WARN-0004                       Run eeh
```

One open incident puts its **code** in the chip and its summary beside it. Several put a severity **tally** in glyphs there and then the distinct codes, most severe first — no summary, because naming one summary while four things are broken reads as the whole story when it is a quarter of it. Duplicate codes collapse; the tally already carries the count.

The chip used to read ` WARNING ` or ` ERROR   `. That word became redundant the moment codes carried severity — `WARN-0004` is a warning because it is spelled that way — so it cost nine columns to say one thing twice, taken from the summary, which is the part being cut off. The chip's *slot* is not redundant: it is the fixed left-hand anchor your eye lands on before reading anything, so the code moved into it rather than the chip going away. The colour stays too — the whole row is painted in the highest open severity's pair, and the chip inverts it.

As the terminal narrows it degrades in a fixed order — the hint goes first, then the summary or the codes give way (codes shed into `+N more`, never half a code, which would be useless to look up), then the chip alone, then nothing. The chip is never truncated: a code is an identifier you look up and paste, and `WARN-00…` is not one. `eeh` is the shell helper for `errors list` (see **Shell helpers** in `endless guide orchestration`), and `errors list` closes by naming `errors clear` — the fault row has no room to spell out the dismissal, so the command it points at does.

Three behaviors are worth knowing before you rely on this:

- **Clearing never deletes.** A recurrence after clearing opens a *new* error beside the cleared one, so a problem that came back is visibly distinct from one that never left.
- **Nothing leaves the fault row on its own.** Neither severity expires: an incident stays on it until a human dismisses it, however long ago it last occurred and even if whatever failed has since been succeeding. An intermittent fault that healed itself out of view would never get fixed, and whether a one-off is still worth knowing about is your call rather than a timer's. That makes fault-row noise yours to manage — `errors clear` is the whole exit.
- **Clearing is not retrying.** `errors clear` means "I have seen this"; making a backed-off job due again is `jobs retry`. They are separate verbs so that tidying your error list cannot silently re-arm a job that is still broken.

The database stores only the index — project, code, source, summary, counts. Each occurrence's full capture goes to `<config-dir>/log/errors.jsonl` and comes back through `--detail`, so the table stays bounded by how many *distinct* things are wrong rather than how often they happen. That file is machine-local: it is not the db-ledger, it is never replayed into the database, and errors emit no ledger events.

Every code's cause and remedy is documented in `docs/errors.md`.

---

## Schema versions and `endless db upgrade`

The database records the schema version it is at, and every `endless-go`
carries the newest version it knows. Opening the database compares the two:

- **Database behind the binary**: the binary backs the database up, then
  migrates it forward. This is how a new release upgrades an existing database.
- **Database ahead of the binary**: refused. An older binary may not write a
  newer database. Upgrade endless, or `endless db restore` the backup taken
  before the upgrade to go back.
- **Equal**: nothing to apply.

Hooks, the tmux status line and background jobs render a refusal silently and
record it as one ERR-0020 incident (`endless errors list`); an interactive
command prints it.

`endless db upgrade` is the explicit path: it backs up, migrates forward, and
reseeds the enum mirror tables, reporting the versions either side. It opens the
database file directly, so it still works when every other command is refusing
the database.

In a self-dev project a binary built inside a task worktree never opens the main
database: `--db main` runs the installed binary, `--db sandbox` the worktree's.

---

## Restoring the database from a backup

Backups run **hourly**, on the background job runner above (`db-backup`), so the
newest one is at most an hour old. `just land` also fires one before a schema
change, and `endless db backup` writes one on demand and prints the path.
Whichever wrote it, a backup is a `VACUUM INTO` copy under `<config dir>/backups/`.
`endless db restore` is the other half — the supported way to *use* one.

Two numbers are easy to confuse:

- **The throttle** is one written backup a minute. Inside that window a backup
  call writes nothing and says so, naming the existing file rather than claiming
  a fresh one. It stops two migrations seconds apart from writing two copies; it
  is not a cadence, and reading it as one is how the newest backup came to be
  nine days old.
- **Retention** is by age, not by count: hourly for 24 hours, then daily for 30
  days, then weekly for a year — about a hundred files at steady state. Every
  write prunes, so the policy holds even on a machine that never runs the
  scheduled job, and the newest backup is never removed. Only files named
  `endless-<timestamp>.db` are considered; anything else in the directory is left
  alone.

```bash
endless db restore --dry-run        # the report you want first, mid-incident
endless db restore                  # restore the newest backup
endless db restore endless-20260810-051500.db   # or a named one (path, or bare
                                                # filename inside backups/)
endless db restore --force          # restore even though something has it open
```

Recovery by hand is a `cp`, and a `cp` gets two things wrong that are hard to
diagnose afterwards. `restore` handles both:

- **Copying over an open database leaves a hot journal.** A read-only
  connection cannot roll one back, so every reader then fails with `database is
  locked`. `restore` enumerates what holds the file open — **by pid and full
  command** — and **refuses**, printing the list. It never kills anything: on
  2026-08-10 the holders were two `session-status --monitor` processes and four
  `endless task show -p` invocations abandoned in pagers for up to 22 days, and
  which of those you want dead is your call, not the tool's. `--force`
  overrides, and says plainly that those processes keep reading the parked copy
  until they are restarted. If neither `lsof` nor `/proc` is available to ask,
  that counts as unsafe too, not as an all-clear.

- **Backups are rollback-journal, the live database is WAL.** `db backup` uses
  `VACUUM INTO`, which never produces a WAL file, so a plain copy silently
  changes journal mode and every connection then fights for an exclusive lock
  trying to switch back. `restore` re-establishes `journal_mode=WAL` afterwards
  and runs `PRAGMA integrity_check`, failing loudly on anything but `ok`.

The restore itself is reversible: the pre-restore database and any `-wal` /
`-shm` / `-journal` sidecars are moved to `<config dir>/pre-restore/` before the
backup is copied into place, and the final report names the parked file. Moving
the sidecars is not tidiness — a stale `-journal` left beside a fresh database
is the hot-journal failure all over again.

Backups are validated before anything is touched: the file must open read-only,
pass `integrity_check`, and actually be an Endless database. Nothing here goes
through the normal connection helper, which applies schema on connect — a
restore that quietly migrated would defeat the point, since the usual reason to
restore is that a migration ran when it should not have.

Inside a self-dev worktree, restore takes the ordinary explicit `--db`. Unlike
`db backup`, which `just land` fires unattended and always aims at main, a
restore is destructive and aimed by hand.

---

## Go module release checks (`endless-go gomod`)

Three commands that check a Go module before it is released. They work on any
Go repository, not only on an Endless project, and need no database: a
repository's justfile calls `endless-go` directly. There is no `endless`
wrapper. Results go to stdout, as text or with `--json`. A refusal goes to
stderr and exits 1, so a recipe can gate on the exit code. **None of them tags,
pushes or starts a release** — the user does that.

| Command | What it answers |
|---|---|
| `endless-go gomod next-version [DIR] [--json]` | The module's next version, from its API diff since the previous tag |
| `endless-go gomod floors MODULE [--root DIR] [--repo URL] [--json]` | Which go.mod files under DIR require MODULE (or a module nested under its path), at what version, and whether that version is published |
| `endless-go gomod release-check [DIR] --version vX.Y.Z [--no-test] [--json]` | Whether DIR is ready to be tagged at that version |

DIR defaults to the current directory and must hold a go.mod.

**Tags** are found by directory prefix: `vX.Y.Z` for the module at the
repository root, `<dir>/vX.Y.Z` for a module nested at `<dir>`. The previous
tag is the highest release version. Prereleases do not count.

**next-version** extracts the previous tag and HEAD from git (the whole
repository, with `git archive`) and loads each with `GOWORK=off`. Your
environment passes through unchanged, `GOEXPERIMENT` and `GOFLAGS` included.
It then diffs the module's importable API with `golang.org/x/exp/apidiff`,
leaving out internal and main packages, as `apidiff -m` does. Any incompatible
change proposes a minor bump on v0 or a major bump on v1+. Anything else
proposes a patch. A module with no tag proposes v0.1.0. It warns when a
require crosses a 0.X boundary between the tag and HEAD, but the warning
never changes the proposal. Uncommitted changes are not part of the diff, and
it says so when there are any.

**floors** walks every go.mod under `--root`. It skips `vendor`, `testdata`
and directories whose names start with `.` or `_`, as the go command does.
The Go module proxy (whatever `GOPROXY` names) decides whether a version is
published. When the proxy has no such version, `git ls-remote` on the
module's repository labels it either `tagged-not-resolvable` or
`never-tagged`. The repository URL is `https://host/owner/name` for
github.com, gitlab.com, bitbucket.org and codeberg.org, and
`https://<module path>` elsewhere. `--repo URL` overrides it. A require the
go.mod replaces shows as `replaced`, together with its upstream state. A
replace binds only the module that declares it, so a replaced floor on a
version that was never published still breaks every module that depends on
it. `v0.0.0-00010101000000-000000000000`, the placeholder for a module that
only a replace provides, is `placeholder`. floors exits 1 when any floor is
unpublished.

**release-check** lists every failure in one run. It refuses when:

- the worktree is dirty
- HEAD differs from origin's default branch (read with `git ls-remote`, so no
  ref moves)
- the module path differs from what origin's URL and the directory imply,
  including `/vN` from v2 on
- go.mod has any replace directive
- any require is unpublished
- `go mod tidy -diff` reports changes
- the tag already exists locally or on origin
- the version is not above the previous tag
- the next version cannot be proposed

If every one of those checks passes, it runs `go test ./...` with
`GOWORK=off` in the module, and in `DIR/test` when that is a module of its
own. `--no-test` skips the tests. It prints the next-version proposal and
warns when `--version` differs from it. The Release workflow's own tests are
still the final gate: a run on macOS cannot catch a failure that happens only
on Linux.

---

## File layout

A quick map of the files and directories Endless manages.

### Per-project (under `<project>/.endless/`)

| Path                                                         | Purpose                                                                                  |
|--------------------------------------------------------------|------------------------------------------------------------------------------------------|
| `.endless/config.json`                                       | Project-local Endless config (tracking mode, custom settings).                            |
| `.endless/db-ledger/db-entries-<node>-<seq>.jsonl`           | Write-ahead log of all DB writes. **Committed to git** — the SQLite DB is rebuilt from these on every clone.  |
| `.endless/tasks/e-NNNN/{plan,outcome,analysis}.md`           | A task's document mirrors, beside that task's suite files. Written and committed on the **main checkout** by `task update`, never on a task branch. The DB columns are the source of truth — these are projections of them, and the `doc-mirrors` job rewrites any that drift. Never hand-edit one. |
| `.endless/decisions/ED-NNNN.md`                              | A decision's body, same rules. Decisions are not task-scoped, so they do not live under `.endless/tasks/`. |
| `.endless/worktrees/e-<id>/`                                 | The per-task git worktree — one canonical name per task; named alternates are not recognized. Need a second checkout? File a child task. **Gitignored.** |
| `.endless/worktree.json`                                     | Current session's task → worktree mapping (companion file).                              |
| `verbs.jsonl`                                                | Registered action verbs at the project root, one JSON object per line. Auto-committed to main as a global-config artifact. A legacy `verbs.json` array, if present, is migrated to JSONL on first load. |

### Critical: `.endless/db-ledger/` is committed to git

The `.endless/db-ledger/` directory holds the database write-ahead record — JSONL ledger entries that the SQLite DB is rebuilt from on every clone. **Must be committed to git.** Clone-completeness means task state travels with the repo. Do not add `.endless/` or `.endless/db-ledger/` to `.gitignore`.

This directory was previously named `.endless/events/`. The old name biased readers (human and LLM) to treat the files as discardable logs — which they are not. Existing installs auto-migrate.

If you see "Endless: auto-record session activity" commits in `git log`, those are the ledger / verbs.jsonl auto-commits. **Never discard those commits.** They are durable state.

### Global (per-machine)

| Path                                          | Purpose                                                                  |
|-----------------------------------------------|--------------------------------------------------------------------------|
| `~/.config/endless/endless.db`                | SQLite DB (rebuildable projection of all project ledgers).               |
| `~/.config/endless/backups/endless-<ts>.db`   | Backups (`VACUUM INTO`), written hourly by the `db-backup` job and before every schema change. Retained hourly for a day, daily for a month, weekly for a year. Restore one with `endless db restore`. |
| `~/.config/endless/pre-restore/endless-<ts>.db` | The database a restore replaced, parked with its sidecars so the restore is reversible. Not rotated — delete by hand. |
| `~/.config/endless/config.json`               | Per-machine Endless config (node_id, defaults).                          |
| `~/.local/bin/endless`                        | Python CLI entry point (the `uv tool install -e .` shim; location follows `uv`). |
| `/usr/local/bin/endless-go`                   | The Go binary — every Go entry point is a subcommand of it (`hook`, `event`, `tmux`, `sandbox`, …). |
