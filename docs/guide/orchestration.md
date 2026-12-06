# Orchestration: Worktrees, Shell Helpers, Spawning

How sessions are isolated, navigated, spawned, and handed off. Everything multi-session lives here.

---

## Worktrees

Every task you claim gets its own git worktree. All work happens there — never in the main checkout's working tree.

### Why

- **Isolation.** Multiple sessions can work on multiple tasks concurrently without stepping on each other.
- **Clean main.** The main checkout's working tree stays clean. Switching between tasks doesn't require stashing.
- **Reviewable history.** When the task lands, its commits arrive on `main` together via `worktree land`.

### Auto-creation on claim

```bash
endless task claim <id>
endless task claim <id> --unattended        # no Claude session to bind (manual work, a plain shell, cron)
```

This:

1. Sets the task status to `underway`.
2. Binds the task to your session.
3. Creates a git worktree at `.endless/worktrees/e-<id>/` rooted on a fresh branch `task/<id>`.
4. Writes companion metadata to `.endless/worktree.json` (task_id, base_branch, branch, timestamp).
5. Ends with the ONE next step for whoever ran it, rather than a menu:

   | You ran it from | What claim does |
   |---|---|
   | inside a Claude session | prints `/cd <worktree>`. The session is already here; only its working directory is in the wrong place. |
   | a shell beside a live Claude pane | binds the task to that session (unchanged) and prints `session goto ES-NNNN`, the way over to it. Nothing is launched — the session already exists. |
   | a shell, in tmux | starts Claude on the task, through the same `spawn-window` seam `task spawn` uses — a new window, laid out the same way, minus spawn's handoff. Your shell is left exactly where it was. |
   | a shell, no tmux | refuses, naming `--unattended`. There is no session, and no window to start one in. |
   | `--unattended` | prints the worktree and stops. You said there is no Claude session and you want none. |

   It used to print "To work on this task, choose one:" instead, and on a
   re-claim — the case that reaches it most often — both options were dead ends.
   Option 1 was `task spawn`, refused for any task that has ever been claimed.
   Option 2 taught a worktree-switching shell helper `endless shell-init` has
   never defined.

   The facts above that step are printed as aligned labels, and the worktree is
   the only path among them — the per-worktree sandbox directory used to be
   printed beside it, and readers cd'd into that one instead of the checkout.
   Ask for it when you want it: `endless worktree sandbox`.

The branch name is the task id and nothing else — no title slug, and no pattern to configure. That makes it a pure function of the id: anything holding the id can construct the branch name instead of looking it up, and renaming a task can never leave its branch describing what the task used to be called. Nothing records the name anywhere, because nothing has to.

One task gets exactly one worktree: `.endless/worktrees/e-<id>/`. Only that canonical name is recognized — a directory created by hand under any other name simply isn't seen as the task's worktree. When you need a *second* checkout for the same line of work — an A/B comparison, running one copy while editing another, a `git bisect`, or a throwaway snapshot — file a **child task** and claim it. The child gets its own `e-<child-id>/` worktree (and its own sandbox), so the two checkouts are first-class, independently tracked, and land or drop on their own.

### Project bootstrap hook

A fresh worktree often needs project-specific setup endless can't bake in — Go's `go.mod` replace paths resolve from the main checkout but not a worktree, Node needs `npm install` or a `node_modules` symlink, Python may need a venv, Rust a `target/` clean, and so on. Endless makes this pluggable: if `<project-root>/.endless/hooks/post-worktree-create.sh` exists and is executable, endless runs it right after the worktree is created.

- **Discovery.** The main checkout's `.endless/hooks/post-worktree-create.sh` (tracked and version-controlled in your repo). Endless ships no default — each project writes its own.
- **Invocation.** The script is exec'd directly (its own shebang) with **cwd = the new worktree** and **`$1` = the worktree path**. No shell-string interpolation.
- **Failure is non-fatal and loud.** If the hook exits non-zero, endless keeps the worktree and prints a warning naming the script, exit code, worktree path, and the command to re-run it.
- **The hook must be idempotent / re-runnable.** Because there's no teardown, completing a failed bootstrap is just re-running the hook. Write it so a second run on an already-bootstrapped worktree is a safe no-op (or a clean regenerate).
- **Seeding is not this hook's job.** Put what goes into the worktree's sandbox in `seed-sandbox.sh` (below), which runs after this hook and before every verify. This hook runs once per worktree; that one runs on every `endless task verify`.

### Built-in worktree extensions

Before the project's hook, Endless runs its own **worktree extensions**: fixed, built-in steps that recognise a worktree by what is in it and need no script in the project. Unlike the hook, they run again before every session start in an existing worktree — `task spawn`, `task claim`, `task prime`, `session resume` and `session goto --resume` — so a worktree created before an extension existed, or one whose file was later deleted, is brought up to date the next time a session enters it. A failing extension prints a warning naming itself and the worktree, and the spawn, claim or resume goes on without it.

There is one today, **Go support**. Go finds a `go.work` by walking up from the current directory, and a task worktree lives inside its main checkout, so a `go.work` in the main checkout is found from the worktree and Go refuses to build there (`directory prefix . does not contain modules listed in go.work`). The nearest `go.work` wins, so the extension writes the worktree its own: in any worktree holding a `go.mod` (outside `.endless/`, `vendor/` and `testdata/`) that has no `go.work` yet, it runs `go work init` and `go work use` for every module in the worktree, nested `test/` and `examples/` modules included, and nothing outside it. A worktree that already has a `go.work` — tracked in the repo, or generated by the project's own hook, which runs after and has the last word — is left alone. It never writes `.git/info/exclude`: when the repo's `.gitignore` does not cover `go.work`, it prints a warning to add `go.work` and `go.work.sum` there, which is the agent's to do on its branch.

A worktree with a `go.work` runs Go in workspace mode, so `go mod vendor` refuses there, and a branch that raises a `go.mod`'s `go` line past the workspace's needs `go work use` run again; Go's error names that fix.

Each piece of a task's content — plan, analysis, outcome, reason, notes — has a **document mirror** on the main checkout, named after it: `.endless/tasks/e-NNNN/plan.md`, `analysis.md`, `outcome.md`, `reason.md`, `notes.md`, in the same directory as that task's suite files. The database row is the source of truth; the file is a projection of it, written so a human can read it on GitHub without a database.

`endless task update <id> --plan-file <path>` writes the row and the mirror, and commits the mirror on main straight away. It does **not** create a worktree, and it never writes into one. So setting a plan on an unclaimed task touches only the DB and main — no stray worktrees for tasks you aren't working on yet, and nothing waiting on a land.

A worktree cut from main carries whatever mirrors main had at the fork point, as ordinary tracked files. Leave them alone: a hand-edit desyncs the database and is overwritten by the next sweep, and the Claude hook refuses one. Your task's own suite files in that same directory (`verify.toml`) ARE yours to write.

### The worktree's sandbox

Every worktree gets a **sandbox**: a directory at `<worktree>/.endless/sandbox/`
holding the isolated state that worktree's task is exercised against. A
throwaway database, a fixture spreadsheet, an API document, credentials that
must not be the real ones — essentially no real project has none of that, which
is why every project gets one rather than only projects that opted in.

Three properties, and they are the whole design:

- **It lives inside the worktree.** So its path is composition — the worktree
  path plus a fixed segment — and no environment variable carries it. Nothing
  can be exported once and silently route a later command at another worktree's
  state.
- **Its lifetime is the worktree's.** Drop or reap the worktree and the sandbox
  goes with it, which makes orphaned sandboxes structurally impossible rather
  than something to manage. Anything that must outlive the worktree does not
  belong in a sandbox — commit it.
- **Its contents are yours, not endless's.** Endless creates an empty directory
  and writes a `.gitignore` containing `*` so the sandbox keeps itself out of
  git without your `.gitignore` needing an entry. What goes in is declared by
  your `.endless/hooks/seed-sandbox.sh`, run with **cwd = the worktree**,
  **`$1` = the worktree path** and **`$2` = the sandbox path**. Endless adds
  nothing else: it cannot know which of a checkout's files your task needs,
  and copying them in is the exact accident a sandbox exists to prevent.
- **It is reset, not accumulated.** `endless sandbox reset` clears the
  sandbox, rewrites the `.gitignore`, then runs your `seed-sandbox.sh` — the
  main checkout's copy, like `post-worktree-create.sh`. Endless runs it after
  `post-worktree-create.sh` when a worktree is created, and `endless task
  verify` runs it before every run, so a suite always starts from the seeded
  state and never from what the last run left behind. It is the only way the seed hook runs; run it yourself to start
  over. A seed hook that fails fails the reset — and the verify.

Nothing creates a sandbox on demand. If one is missing, the command that needed
it refuses rather than quietly building one, because a directory endless expects
to exist and does not is worth understanding rather than papering over.
`endless worktree sandbox [E-NNNN]` names the path; `endless sandbox reset`
recreates it.

**For a tree that cannot take extra files** — one whose worktree contents are
themselves a git repository, a build that must stay hermetic, CI that runs
`git clean -xdff` — set `"sandbox_root": "<path>"` in the project's
`.endless/config.json`. Sandboxes then live at `<path>/<worktree-dir-name>`
instead. It is a project-level setting; worktrees that could each answer
differently would be a fleet nobody could reason about.

### Getting into the worktree

Direct form:

```bash
cd "$(endless worktree for-task <id>)"
```

Or via shell helpers (next section).

### Writes stay inside your worktree

Once you hold a claimed task whose worktree exists, a Claude hook refuses any
write whose **target** is outside that worktree — a Write/Edit by absolute path
into main, and a shell command that would write there (`sed -i`, `> file`,
`tee`, `mv`/`cp`/`rm`, `gofmt -w`, …). Both are judged by the same rule, and a
shell refusal carries the same message a Write to that path gets. Reads are
never refused.

Always writable, wherever you are: temp dirs (`/tmp`, `$TMPDIR`, your
scratchpad), device files (`/dev/null`, …), `~/.claude`, Endless's config
directory, and your worktree's own corner of the shared `.git` — its admin
directory (`.git/worktrees/<name>/`, where a stale `index.lock` lives) and
`.git/info/endless/`. The rest of `.git` (config, hooks, refs) is shared by
every worktree and stays refused. Nothing else outside the worktree is
writable, and there is no per-write override.

Shell commands are recognized heuristically: redirects and the common
file-writing verbs are. What cannot be resolved to a concrete path is allowed
without comment — a target behind a variable (`> "$OUT"`), interpreters
(`python -c`, `node -e`, `awk`), scripts and build tools (`./x.sh`, `make`,
`just`), and `xargs`. The hook catches mistakes; it is not a sandbox. `endless`
commands are never judged — their writes to main (the ledger, mirrors) are by
design.

Git commands that rewrite a working tree (`restore`, `checkout`,
`reset --hard`, `stash pop`, `clean`, `apply`, `pull`, …) count as writes to
the repository they run in. That rule is on trial; a project turns it off with
`"checks": {"bash_git_writes": "off"}` in `.endless/config.json`.

### Choosing the database (`--db`)

When endless develops endless, a self-dev worktree (a `.endless/worktrees/e-NNN`
checkout of a project whose `.endless/config.json` has `"self_dev": true`)
must say which database every command operates on. There is no default — you
pick per invocation:

- `--db main` — the main database at `~/.config/endless/endless.db`. Use it for
  **managing the project**: filing tasks, claiming, status updates, ledger entries.
- `--db sandbox` — this worktree's throwaway DB, inside the sandbox directory
  endless provisions alongside the worktree. Use it for **testing endless
  itself** so experiments never touch the main database. You do not need the
  sandbox's path to use the flag, and nothing prints it at you; when you do
  want it (pointing a SQL client at that database is the case that does),
  `endless worktree sandbox [E-NNNN]` prints it.

```bash
endless --db main task add "Fix the thing"     # before the command
endless task add "Fix the thing" --db main      # or after — position doesn't matter
endless db path --db=sandbox                    # print a DB path without opening it
```

The flag is **mandatory by design** inside such a worktree, and is never an
environment variable — nor cwd: either could silently route every later command
to the wrong DB, and cwd does it without even an export. Outside a self-dev
worktree (the main checkout, or any downstream project that uses endless as a
tool) `--db` is neither required nor needed.

`endless-go` takes the same two words, so one vocabulary serves both layers:

```bash
endless-go --db main session-query list-live --project-root <path>
endless-go --db-dir /tmp/throwaway event emit …   # name a directory outright
```

Run a DB-opening `endless-go` subcommand inside a self-dev worktree without one
and it **refuses**, naming the remedy. That refusal is the backstop for the case
the Python CLI never sees: a binary invoked directly from inside a worktree.
Without it such a command answers from the worktree's sandbox and says nothing,
which reads as a short but plausible answer rather than as a mistake.

### Which database answered (the provenance line)

Every command that opens a database says which one, so a wrong answer is not
indistinguishable from a right one:

```
$ endless --db sandbox task active
E-101  now  underway  …
# db: sandbox (e-101)
```

The rule is **announce what the invocation resolved, when it could have
resolved otherwise** — so the database is named in a self-dev project (either
one could have been right), the project only when it is not the one enclosing
cwd, and nothing at all for a surface pinned in code (the hook, tmux, the status
views), where you could not have influenced the choice.

Where it appears:

- **Agent-facing output** carries it at BOTH ends, byte-identical, so `| head`
  and `| tail` each leave something sufficient on its own.
- **Human output** carries the trailing copy, dimmed.
- **`--json`** carries it as an `_answered_from` field, so it survives `| jq`.
  The line is never written to a machine render.

  A payload that was a bare array is now an object with a `rows` key — the shape
  `session status --json` and `project status --json` already used:

  ```
  $ endless task active --json
  {
    "_answered_from": {"db": "main", "db_dir": "…"},
    "rows": [{"id": "E-101", …}]
  }
  ```

  The wrap happens whether or not there is anything to announce, so the shape
  never varies between invocations — and a result with NO rows still names the
  database it asked, which is the case where it matters most.
- **`--tsv`** carries nothing: its rows are the columns of arbitrary SQL, with
  no header row, so an extra column would silently change what every
  `cut`/`read` consumer sees.
- A command that never opened a database says nothing.
- **Output meant to be captured or `eval`'d carries nothing** —
  `endless shell-init`, `session use`, `session cd`, `session id`,
  `worktree for-task`, `worktree sandbox` and the like. Their stdout is a value
  for another program, and a trailing line would become part of it: a path with
  a second line is not a directory. `cd "$(endless worktree for-task E-101)"`
  gets exactly the path.

### Inspecting

```bash
endless worktree list                       # all worktrees for the current project
endless worktree show <slug-or-id>          # detail for one
endless worktree current                    # what worktree is cwd in (or "none")
endless worktree for-task <id>              # resolve a task ID to its path
endless worktree sandbox [<id>]             # the worktree's sandbox dir (cwd's, or a task's)
```

### Stale worktrees (`worktree sync`)

A worktree branched before a change landed does not have that change, and keeps
not having it until someone rebases. A fix to a file every task shares can
therefore reach `main` and reach no working checkout at all — invisibly, in
every worktree at once.

```bash
endless worktree sync                       # report which worktrees are behind
endless worktree sync --apply               # rebase the ones that safely can be
```

Dry run by default. It skips any worktree holding uncommitted changes (that is
a session's in-flight work) and the one you are standing in, aborts and reports
a rebase that conflicts, and never removes anything. A worktree it cannot sweep
is left exactly as it was, for its own session to rebase in place — unless the
abort itself fails, in which case sync reports it STUCK (still mid-rebase) and
prints the `git rebase --abort` that clears it.

### Why a worktree is unsettled (`task unsettled`)

`session status` gives every row one column between the task-type letter and the id, answering *is there work product here, and where is it?*

| Mark  | Meaning                              | Example                                       |
|-------|--------------------------------------|-----------------------------------------------|
| **~** | Not yet determined                   | A clean worktree whose unlanded state nothing has computed yet |
| **◆** | Work product, still outstanding      | Anything unsettled — see the sub-states below |
| **⊙** | No work product yet                  | Never spawned, or claimed and still empty     |
| blank | Work product, and all of it landed   | `unverified` with a clean, landed worktree    |

**~** is tested first, ahead of ◆. The expensive half of the verdict — "do this branch's commits hold content the base branch lacks?" — is computed by a background job and *read* by the display, never computed by it; when the job has not got to a worktree yet, the column says so rather than reporting a state derived from something else. Normally you see it for one interval: the monitor's own refresh is what fires the job. It appears on a fresh clone, on a machine where no monitor has run, and for a few seconds after a commit moves a branch tip.

It is narrower than that rule alone suggests. A task with **no worktree** is known — there is nothing to land. A **modified** worktree is known to be unsettled, because `git status` stays live and is re-read every tick. So **~** means specifically: this worktree is clean, and whether its commits reached the base has not been worked out yet. Like ⊙, it does **not** un-dim a row.

**⊙** does not distinguish "nobody has picked this up" from "a session is sitting on it and has produced nothing" — deliberately. They are the same fact about the work, and the action icon and status already tell them apart. What counts as work product depends on the task type. A **todo** or **bugfix** has produced work once it has landed at least once, whatever its status — so a task that lands mid-flight and keeps working reads blank, not ⊙. A **research** or **brainstorm** task delivers outcome text rather than code and normally never lands, so it is judged by status: blank once it reaches `unreviewed` or `completed`. One consequence worth knowing: a code-bearing task whose work reached the base branch without `endless worktree land` recording it has no landing record, so it reads ⊙ even though its status says it shipped.

An **epic** row is the exception: its column reads its descendants, not itself. An epic's status is derived from its children and its own branch is normally empty, so neither says whether it has produced anything. So for an epic, ◆ means any descendant's worktree (or its own) is unsettled, **~** means one of them is not yet determined, blank means at least one non-epic descendant has reported work (reached `unverified` or beyond), and ⊙ means none has. Each descendant still holding a worktree costs one extra verdict per tick while the epic is on screen.

**◆** is a union of two sub-states which need **opposite fixes**, so the marker alone doesn't tell you what to do:

| Sub-state    | Meaning                                | Fix                        |
|--------------|----------------------------------------|----------------------------|
| `modified`   | Uncommitted working-tree changes       | Commit or discard          |
| `unlanded`   | Commits whose *content* is not yet on the base branch | `endless worktree land <id>` |

Because ◆ means *there is still something to do here*, an unsettled row is never rendered dim — not when its status is terminal (`confirmed`/`assumed`/`completed`), not when its phase is `later`/`maybe`. Dim reads as "done, ignore me", which is precisely the wrong signal for a worktree still awaiting a land. ⊙ means the opposite and does **not** un-dim a row: a never-started `later` task should still read dim.

`task unsettled` expands the marker:

```bash
endless task unsettled <id>                 # full breakdown for one task
endless task unsettled --all                # survey every worktree, one line each
endless task unsettled --all --include-settled   # include the settled ones too
```

A target is required — bare `task unsettled` is an error. The survey walks every worktree on disk and probes each with git, so it is asked for explicitly rather than stumbled into.

The per-task form lists exactly which files are uncommitted — separating **your** work from endless's own auto-managed files (`verbs.jsonl`, ledger entries), which `worktree land` commits for you — and which commits are not yet on main, with the land command to run.

It is the inverse of `task landed`, and the ◆ marker, this explanation and the worktree reaper now all read the **same answer** — one exact verdict, computed once by a background job and cached per branch tip under the repository's `.git/info/`. They cannot disagree about what has landed.

They reach it by different *modes*, and the difference is about what each one does on a miss. The ◆ column is **read-only**: no cached answer means **~**, because a display that repaints every two seconds must never pay for a half-second comparison per row. `task unsettled` and the reaper **compute on a miss** — a direct question deserves a real answer, and a decision that ends in a deleted directory must not act on a guess. (For a while the reaper used a cheap SHA-containment test instead, wrong only in the direction that refuses to reap, because it ran on every tool call and the exact probe cost ~90s per sweep. It no longer runs there, so it no longer needs the approximation, and the worktrees that test could never reclaim — work that landed under rewritten SHAs with nothing recorded — are reclaimable again.)

The probe fails **closed**: a git call that cannot run makes the verdict *undetermined*, which still marks the row ◆ and records an error, rather than reporting a tree nobody could inspect as clean. *Undetermined* and **~** are different facts — the first means a probe ran and failed, the second that none has run — so they get different marks and only the first raises an incident.

**Unlanded is measured by content, not by SHA.** `worktree land` rebases before it fast-forwards, so the base branch receives a *copy* of every commit under a new hash while the branch keeps the original. Comparing hashes therefore reports landed work as unlanded forever, and the count grows with every later land. Endless compares the two commit series with `git range-diff`, which pairs them by similarity — so a commit that landed after a conflict was resolved, and no longer has even the same diff, is still recognised as in. The comparison is not free — about half a second per worktree — which is why it is computed once per branch tip and cached rather than re-run per row. A cold `--all` still pays for every worktree it cannot find an answer for, bounded by a worker pool rather than run serially; a warm one is a directory listing.

What it deliberately does *not* decide: a branch can hold commits genuinely absent from the base and still not be worth landing, because the base moved past them by another route. Those correctly read `unlanded`; whether to land them is yours to judge.

Distinct from `worktree check`, which reports *handoff anomalies* and is deliberately silent about commits ahead of main (the normal pre-land state). Use `worktree check` at handoff; use `task unsettled` when you want to know why something hasn't landed.

### Committing your work

**Endless never commits your work for you. You commit it, on the task branch, before you hand off and before you land.** Nothing downstream does it on your behalf.

From inside the worktree:

```bash
git status --short                                   # see what's yours
git add -A -- ':!.endless/db-ledger' ':!.endless/verbs.jsonl'
git commit -m "E-<id>: what changed"
```

#### The commit message

**Form: `E-<id>: <verb-first summary>`.** The id of the task the change belongs to, a colon, then what the commit does — imperative mood, lower-case after the colon, no trailing period, one line:

```
E-101: route closed tasks to ⇥ instead of ⁇ in session status
E-102: show session provenance on `task show`
E-103: add the missing commit-your-work step to the guide
```

Your commits ride into `main` on `worktree land`, so the subject line is what `main`'s history says about the task forever. The id prefix is the load-bearing part: it makes every landed change traceable back to the task that justified it (`git log --grep 'E-101'`), which is the whole point of tracking intent. Endless's own auto-commits never lead with a task id — they use subjects of their own (`Endless: task.status_changed E-101 → unverified`, `lesson: <summary>`) — so yours and its are distinguishable at a glance in `git log --oneline`.

One task's work is normally one commit; split into several only when the steps are independently reviewable, and prefix each with the same id.

#### The `Endless-Task` trailer

Every commit on a `task/<id>` branch also gets an `Endless-Task: E-<id>` trailer, added by Git hooks rather than by you, so `git log --format='%(trailers:key=Endless-Task,valueonly)'` maps commits to tasks without parsing subjects, and the link survives a rebase. The `E-<id>:` subject prefix stays: CI run titles show the subject. Don't add the trailer yourself; a message that already has one is left alone.

The hooks call `endless git-hook prepare-commit-msg` and `endless git-hook commit-msg`. The first adds the trailer to a message given with `-m`, `-F`, `--amend` or a merge; the second adds it after an editor closes, so an empty message still aborts. Neither adds anything on another branch or a detached HEAD, and neither ever fails a commit. `--no-verify` skips `commit-msg` only, so an editor commit made with it goes without.

`endless project init` sets the hooks up, by what the repo already uses:

| The repo has | `project init` |
|---|---|
| lefthook | adds Endless's commands to `lefthook-local.yml`, or to `lefthook.yml` when `git_hooks.lefthook_file` is `committed` (guarded by `command -v endless`, for clones without Endless), and runs `lefthook install` if lefthook's hooks are not installed yet |
| no hook manager and no Git hooks | asks: lefthook, or a plain hook (`none`), which writes `prepare-commit-msg` and `commit-msg` into the directory `git rev-parse --git-path hooks` names. `--git-hooks=lefthook\|none` answers without asking; `--infer` takes `none` |
| Git hooks and no manager | offers to move them into lefthook: `lefthook install` renames each to `<name>.old`, and `lefthook-local.yml` runs it from there, since its path is this clone's. Declined, init finishes without the trailer and says why |
| husky, or another manager | finishes and prints the line to add to that manager's `prepare-commit-msg` and `commit-msg` hooks (for husky, `.husky/prepare-commit-msg` and `.husky/commit-msg`) |

Endless never overwrites, renames or removes a hook file or a `core.hooksPath` it did not write. That includes not naming an event in lefthook's config when a hook file lefthook did not install already handles it: lefthook would rename that file. lefthook reads `lefthook-local.yml` from a worktree's own top level, and only beside a `lefthook.yml`, so init creates a minimal `lefthook.yml` where there is none, lists `lefthook-local.yml` in the repo's `.git/info/exclude`, and task worktree creation copies the main checkout's copy into each new worktree. Without lefthook installed, init says how to install it.

`endless git-hook status` says whether commits on task branches in the current checkout will get the trailer, and if not, why; it exits 1 when they won't. `git_hooks.report` (`on` by default) is the setting the coming `endless doctor` check honors.

Endless auto-commits a fixed, narrow set of its own files — and none of them is your work:

| Path                                                 | Committed by                                       |
|------------------------------------------------------|----------------------------------------------------|
| `.endless/verbs.jsonl`                               | endless, on `worktree land`                        |
| `.endless/db-ledger/*.jsonl`                         | endless, on the main checkout, via the event hook  |
| `.endless/LESSONS.md`                                | endless, on the main checkout, at write time       |
| `.endless/tasks/e-<id>/*.md`                         | endless, on the main checkout, at write time       |
| `.endless/tasks/e-<id>/verify-*.ctrf.json`           | endless, on the main checkout, on a passing `task verify` |
| `.endless/decisions/ED-<id>.md`                      | endless, on the main checkout, at write time       |
| **everything else — source, docs, tests, config**    | **you, with `git commit`**                          |

All but the first never wait for `land`: a ledger entry is committed by the event hook as it is written, a lesson by `endless lesson write`, and a document mirror by `task update` / `decision add`. Each lands on the main checkout, in a single-file commit, from wherever you ran the command — which is why recording a correction, or attaching a plan, does not oblige you to re-land a task that was already finished.

None of them ever reaches a task branch. Mirrors used to, and the cost was measurable: of 139 genuinely-unlanded commits across 133 worktrees, 123 were mirrors, and 44 of 56 worktrees read as unlanded for no other reason. That backlog was swept off the branches once, by a one-time migration; nothing creates it any more, so there is no standing command for it.

The two exclusions in the `git add` above are not cosmetic. Ledger entries are recorded **on the main checkout only**; a ledger commit that rides a task branch into `main` would rebase a branch-authored segment into shared database history, so `land` refuses outright (`the branch has N commits modifying the database ledger`). A blanket `git add -A` in a worktree the event hook has written to is the usual way that happens. Leave both paths alone and let endless commit them.

That same partition is why "auto-commits endless-managed modifications" in step 1 of `land` below is not a safety net for *your* files. If your changes are still uncommitted, `land` refuses:

```
worktree for E-<id> has uncommitted user changes; cannot land.
```

The omission surfaces under three different names, all meaning "you never committed": `worktree check` reports the files as a handoff anomaly, `task unsettled` reports the worktree `modified`, and `land` refuses. Commit **before** you flip the task to `unverified` — work that exists only in a dirty working tree isn't reviewable, and the user can't land it without writing your commit for you.

### Landing the work

**Do not run `worktree land` (or `worktree drop`) without asking your user first — every time, including when you are certain the work is done.** This is a standing rule, not a per-task instruction: a session that has lost its original prompt to a context compaction still may not land on its own initiative.

Why it is the user's call and not yours:

- Landing publishes your branch into shared `main` history and advances it. Undoing that means rewriting `main`.
- `unverified` means *awaiting the user's verification*. Landing your own work asserts the verification you were told not to perform — and `assume` is for "I can't test this," not for "I've decided it's approved."
- The user is the only one who knows what else is in flight: other worktrees mid-rebase, a release in progress, work that should land in a particular order.

So: reach `unverified`, hand over the one command that verifies it, and stop. Landing is what happens after your user says so.

When your user has said to land:

```bash
endless worktree land <id>
endless worktree land <id> --dry-run        # preview without making changes
endless worktree land <id> --check          # pre-flight: one Landable line, or the refusal
endless worktree land <id> --keep-status    # land, but leave the status as it is
```

**A land settles the task, and only a verified task lands.** A `todo` or `bugfix` task lands only from `unlanded` — which the user's own `endless task verify` sets on a pass, at the commit it tested, and an agent's run never does — and only while the branch holds no change past that commit other than Endless's own ledger files. A commit after the pass returns the task to `unverified`, and `task show`, `task list`, `task next`, `task active` and `task verify` say so when they notice. A successful land then sets the task to `assumed`, unless `--keep-status`. A `todo`/`bugfix` task with no verify suite cannot land at all. A `research` or `brainstorm` task is refused outright: its deliverable is the outcome text, never files. Any other type lands without the gate unless it has a suite.

**A task whose delivery submits its work outside Endless does not land** (`pr`, `upstream`; see **Delivery** in `endless guide tasks`). `worktree land` refuses it; from `unlanded`, the user runs `endless worktree push <id>` instead, which pushes the branch as it is, opens or appends to its pull request, and moves the task to `awaiting`. That command is the user's alone — it speaks for them outside Endless — and an agent is refused it. Hand over the push the same way you would a land: as the user's next step, never run.

`--dry-run` is the exception to the rule above: it changes nothing, so use it freely to preview what a land would do. It **rehearses the rebase** — on a throwaway branch in a throwaway checkout, both deleted afterwards — so it answers the only question about a land that is actually in doubt: whether the rebase conflicts, and if so what kind of conflict it is. Your branch, the base branch and the database are untouched either way. It exits non-zero when it predicts a conflict.

**Run `--check` before you set a task `unverified`** — it is not landing, so it is yours to run. It makes every refusal the land would make about the branch, in this order, and stops at the first: uncommitted work in the worktree, branch commits that touch the ledger, a migration clash or pre-land hook veto, the rebase rehearsal, and — in a self-dev project — the compile of the rebased branch, done in the throwaway checkout, never your worktree. It does not need the task verified. Clean, it prints exactly one line, `Landable: E-NNNN onto <base> @<sha>`, naming the base commit the verdict holds for, since the base moves; fix whatever it reports instead, commit, and re-run it. `endless task verify` runs the same pre-flight before the suite, so a branch that would not land is refused before anyone spends a verify on it. `--dry-run` runs it too, under its header.

`land` performs:

1. Auto-commits endless-managed modifications (verbs.jsonl, ledger entries) — these auto-commit to main as global-config artifacts.
2. Rebases the task branch onto the project's current default branch.
3. Fast-forwards that branch to the rebased tip.
4. Records the landing (`task.landed`), and warms the landed worktree's cached verdict — after a rebase-and-fast-forward its branch tip *is* the base tip, so the answer is known without comparing anything. **The worktree directory and its branch stay put** — `land` never removes them. The reaper sweep then runs, right here: a land is what makes *other* worktrees reclaimable, and whoever ran the land is who should see what was reclaimed. It deletes a *settled* worktree — clean, and holding nothing the base branch lacks — once its task has been untouched for longer than `worktree_ttl` (`.endless/config.json`, default 14d) and no live process holds a cwd inside it. A recorded landing is not required: a branch that sits at the base holding nothing is just as disposable as one that landed. A directory nothing was ever recorded about is skipped, since there is no moment to age off. Retention is what makes re-landing work: commit a follow-up on the same branch and land again, and the dir and branch are reused.

**Do not merge to main any other way.** `worktree land` is the single sanctioned path. The exception is global-config artifacts (verbs.jsonl, db-ledger entries) which auto-commit to main directly.

**The default branch is resolved, not assumed.** Endless takes the first of: `default_branch` in `.endless/config.json`; `origin/HEAD`; `init.defaultBranch`; then `main` or `master`, whichever exists. Each candidate must name a branch that actually exists in the repository. If none does, Endless says so and refuses rather than guessing — a wrong base branch silently mis-reports what has landed, and would rebase onto the wrong thing. Set `default_branch` when the repository's convention is anything the detection steps cannot see, or run `git remote set-head origin --auto` to populate `origin/HEAD` on a fresh clone. The same resolution backs `land`, the unsettled verdict and the worktree reaper, so all three agree on what "landed" means — and **editing `default_branch` invalidates every cached verdict**, because they were answers about a different branch.

Landing into a branch that is not `main` is fully supported; nothing in Endless requires the name.

#### When the rebase conflicts

`land` rebases in two places (dropping orphaned auto-commits at the branch base,
then rebasing onto the base branch). If either conflicts, `land` **records the
conflict before aborting the rebase** — the unmerged paths, both sides of every
conflicting hunk, the commit that failed to replay, uncapped — and then refuses
with the facts and one instruction:

```bash
endless worktree diagnose [<id>]            # bare, inside the worktree, works too
endless worktree diagnose <id> --json
```

`diagnose` reads that record and classifies the conflict into one of five kinds,
printing a recovery only for the three it can prove:

| Kind | What it means | What it prints |
|---|---|---|
| already-landed content | The base branch already holds an equivalent of the commit that failed to replay | Reset and re-apply your delta; resolving in place would duplicate the commit |
| orphaned ledger base | Your branch is based on ledger auto-commits the base branch has since amended past | Drop them, when they form an unbroken run at the branch's base |
| auto-file-only | Every conflicting file is one endless writes and commits itself | Restore them from the base branch |
| symbol supersession | Your branch still uses names the base branch has **deleted** | **Nothing.** The names, and why both obvious recoveries would ship broken code |
| semantic overlap | Two intentional edits to the same code | **Nothing.** Both sides in full, and the names they share |

**`land` itself offers no recovery for a source conflict, and that is the
design.** It used to offer two, numbered, for you to pick between — and both put
your side of the hunk back. When the base branch has deleted something your side
still calls, either one produces a land that *succeeds* while shipping code that
fails the first time it runs. Classification is decidable; resolution is not. So
`land` states facts, `diagnose` states the class, and neither prescribes what it
cannot prove. For the last two kinds the honest output is evidence and silence —
a human or an agent with the context has to choose.

`diagnose` reproduces nothing. If no conflict was recorded it says so and exits
non-zero, because a conflict re-derived now would be against today's base
branch, not the one the land failed against. The record lives with the worktree
and is reaped with it.

#### Pre-land gate: migration collisions and `pre-land.sh`

Two worktrees that each add a migration take the same next number. Git sees two
different filenames and rebases cleanly, and the collision surfaces only after
the land, as a migration tool refusing a duplicate version on every connect. So
`worktree land` refuses first, before it rebases anything, and nothing is merged.

- **Built-in check.** Declare the project's migration directories in
  `.endless/config.json`:

  ```json
  "migrations": { "dirs": ["db/migrations"] }
  ```

  Land refuses when the branch **adds** files there **and** the base branch has
  also added files there since the branch forked. It is a git diff over those
  paths, so it works for any migration tool. For numeric names (`00008_x.sql`)
  the refusal names each file's new number; for other schemes it says to
  re-order in the tool's own terms. No `migrations` key → no check.
- **Rewritten base.** For every project, with or without a `migrations` key:
  when the base branch was rebased or amended after the branch forked (a
  `git pull --rebase` on main is enough), the branch still holds the old copies
  of base's commits. Land refuses and the fix is `git rebase <base>` in the
  worktree, which drops the copies; nothing needs renaming.
- **`.endless/hooks/pre-land.sh`** (optional, `chmod +x`), for rules the built-in
  check does not cover. Run with **cwd = the worktree**, **`$1` = the worktree
  path**, **`$2` = the base branch**; `ENDLESS_TASK_ID` and `ENDLESS_BASE_BRANCH`
  are exported. Exit 0 allows the land. Any other exit refuses it: the first
  line of stdout is the one-line summary, the rest is the block for the agent
  (silent → a generic summary plus its stderr). Present but not executable →
  the land is **refused**, not skipped.
- Both the config and the hook are read from the **main checkout**, never from
  the branch being judged.

A refusal is one plain line, then a block between `──── paste this to the
agent ────` and `──── end ────` that you can hand to the agent unchanged. For a
migration collision it says: rebase onto the base branch, rename as shown, check
the migration still holds alongside what landed, reset the sandbox (the sandbox
database already ran the old number), re-verify, land again. `worktree land
--dry-run` runs the same gate.

#### Post-land script

If a task's change needs a one-time action on **main** *after* it lands — most often removing the untracked files a newly-un-ignored path leaves behind (a commit only moves tracked content, so no merge can delete them), or a fixup git won't perform on merge — commit an **idempotent** `.endless/hooks/post-land/e-<id>.sh` (`chmod +x`) on your branch. It rides into main with the task, and `worktree land` runs it once right after the merge:

- **Invocation.** Exec'd directly (its own shebang) with **cwd = the main checkout** and **`$1` = the main checkout root**. `ENDLESS_TASK_ID`, `ENDLESS_MERGE_SHA`, `ENDLESS_WORKTREE_PATH`, and `ENDLESS_BASE_BRANCH` are exported into its environment.
- **Failure is non-fatal and loud.** The merge already advanced main, so a non-zero exit never unwinds the land — endless prints a warning naming the script, exit code, cwd, and the command to re-run it, then reports the land as done. Write the script so re-running it is safe; that is how a failed run is finished.
- Absent script → nothing happens. Present but not executable → a warning, and the step is skipped (the land still succeeds).

#### Post-land residue check

After the post-land script runs (or if none was shipped), `worktree land` verifies the *outcome*: it compares the files that were ignored-and-present on main **before** the land against the files that are untracked-and-present **after** it, and the intersection is **residue** — files a path this land un-ignored left behind that neither the merge nor any script removed. Empty intersection → silent (the common case, and every land that un-ignores nothing). Non-empty → a loud, actionable error listing the residual paths and pointing at the script that should have removed them (or noting none was shipped). It is **non-fatal** — the merge already advanced main — but the land **exits non-zero** so automation notices, because a *later* land could otherwise sweep the residue into a commit. Intentionally-tracked content under an un-ignored path is tracked, never untracked, so it passes silently.

#### Per-branch land settings (`land.toml`)

How a branch lands can be told to `land` by the branch itself, in
`.endless/tasks/e-<id>/land.toml` — a per-task file beside `verify.toml`,
written and committed on the task branch. It travels with the
branch, rebases with the code it describes, shows up in the reviewed diff, and
`land` reads it from the **worktree** (the landing branch) at the moment it
lands, so the agent that wrote the change is the one who says how it lands.

The file is optional, and a missing one means the defaults. Keys always live in
tables, never at the top level, so each setting gets its own section. Anything
`land` does not understand — an unknown table or key, a top-level key, a value
it does not accept, unreadable TOML — **refuses the land before the merge**,
naming the file and the offender: a typo in a landing instruction is never
silently ignored. Fix the file on the branch, commit, and land again.
{{if .self_dev}}
This project is self_dev. Settings that only mean something to Endless landing
itself belong under a `[self_dev]` table, but none exists today — so every key
is refused, and a `[self_dev] schema_order` left on an older branch is refused
by name as retired. Delete it.

In a self_dev land, step 3 is followed by one schema step, behind one database
backup: `endless-migrate up` brings the database to the newest goose migration
the branch carries. It runs on **every** self_dev land (a no-op when the
database is current), so the binary that records the landing never meets a
database missing its own migration — including on the re-run after "recording
the landing failed".
{{else}}
No settings apply to this project yet, so there is nothing to put in one.
{{end}}
### Abandoning a worktree

```bash
endless worktree drop <id>
endless worktree drop <id> --force          # refuses in-use/modified/unlanded/foreign without this
```

Use `drop` when the work is being abandoned (task declined/obsolete). Don't `drop` over `land` to skip review.

`drop` is under the same **ask-first** rule as `land` (see [Landing the work](#landing-the-work)) — more so, since it discards work rather than publishing it. Deciding that a task is abandoned is the user's decision to make, not yours to act on.

#### Diverged history is a reset, never a drop

**Never offer to drop a worktree.** Retention is the design — landing keeps the worktree and its branch so a reopened task still has one, and the reaper reclaims it after a grace period. A retained worktree is recovery state, not leftover mess. "Ask first" is a boundary, not an invitation to keep asking.

`drop` removes a **directory**. A live session is *sitting in* that directory, so dropping it deletes that session's cwd out from under it — the session is orphaned, and the only recovery is recreating the directory by hand. Reach for `drop` only when the *work* is being abandoned.

Twice recently a session recommended dropping a worktree because its git history had diverged from `main`, when no committed work would have been lost and the correct move was to fix the branch **in place**:

```bash
git -C <worktree> rebase main          # replay the branch on current main
git -C <worktree> reset --hard main    # discard the branch's commits, keep the worktree
```

Both leave the directory — and whoever is working in it — intact. "The branch is in a bad state" is a branch problem; deleting the checkout to fix it is like reinstalling the OS to rename a file.

`drop` now refuses when anything is still using the worktree — a non-ended session with the task active, or any process holding cwd inside it — and names which. That refusal is a backstop, not the rule: **if the answer is "reset or rebase", never propose the drop in the first place.** `--force` skips the check; using it to get past a refusal you did not read is how the orphaning happens.

### Commit-to-main policy

`main`'s working tree stays clean. The full policy:

| What                                    | Where it commits          | How                                                                 |
|-----------------------------------------|---------------------------|---------------------------------------------------------------------|
| Task work (code, docs, tests)           | Worktree branch → main    | `worktree land` only                                                |
| Document mirrors (`.endless/tasks/e-NNNN/*.md`, `.endless/decisions/ED-NNNN.md`) | Main directly | Auto by `task update` / `decision add`, at write time; repaired by the `doc-mirrors` job |
| DB ledger (`.endless/db-ledger/`)       | Main directly             | Auto by endless-event hook                                          |
| Verbs (`verbs.jsonl`)                   | Main directly             | Auto on `worktree land`                                             |
| Project config (`.endless/config.json`) | Worktree branch → main    | Follows task work; not auto                                         |

If you see uncommitted changes in main that aren't on the allowlist above, that's a bug worth filing as a task.

---

## Shell helpers

Install the helpers permanently with:

```bash
endless setup shell-helpers
```

This appends `eval "$(endless shell-init)"` to your `~/.zshrc`, so the helpers
regenerate on every shell launch and always reflect the current snippet. To
load them in the current shell without installing, run that eval line directly:

```bash
eval "$(endless shell-init)"
```

This adds the following functions:

| Function | What it does                                                                                                                          | Typical use                                              |
|----------|---------------------------------------------------------------------------------------------------------------------------------------|----------------------------------------------------------|
| `esu`    | "Endless session use." Resolves a Claude session (active one by default, or `<id>` if given) and (a) cd's to its worktree and (b) exports `ENDLESS_SESSION_ID`. Subsequent endless commands then route through that worktree's source. | After `task claim`, run `esu` to drop into the worktree fully bound. |
| `esp`    | "Endless session project." cd's to the project root (main checkout) of the active or given session.                                   | When you need to do something in `main` (e.g. inspect `git log` or pull) and want to come back. |
| `esf`    | "Endless session forget." Unsets `ENDLESS_SESSION_ID` in the current shell. The session keeps running; only the shell's pointer is cleared. | When you're done coordinating one session and want a fresh shell. |
| `esm`    | "Endless session monitor." Live dashboard — re-renders `session status` every 2s until Ctrl-C. Passes through `--all` / `--tree`. `endless session monitor --restart` respawns every one in the tmux session onto the installed binary. | Watching a spawned session work without polling by hand.  |
| `eeh`    | "Endless errors here." Runs `errors list`: the recorded errors for the project you are in, plus how to dismiss them. Takes `--detail` / `--all`, and `--all-projects` to cover the machine the way the `session status` fault row counts. | The fault row says `Run eeh` — this is what it means.    |

`esm` and `eeh` are read-only views and need no session binding.

These helpers move the **shell's** working directory and (for `esu`) set session
routing. They do **not** change **Claude's own** working directory — the one
Read/Write/Edit and a fresh Bash default to. For that, run the `/cd` slash
command inside the Claude session with the worktree's **absolute** path (printed
by `task claim`, or from `endless worktree for-task <id>`):

```
/cd /abs/path/to/.endless/worktrees/e-<id>
```

`/cd` needs an absolute path — it does not expand `~` or `$(...)`. The first
`/cd` into a directory triggers a one-time trust prompt, and `/cd` requires
Claude Code v2.1.169+. Run it once after `task claim` so every tool defaults to
the worktree instead of main. `/cd` and `esu` are complementary: `/cd`
fixes Claude's working directory, `esu` fixes shell session routing. A claimed
session that hasn't `/cd`'d into its worktree is refused tool use until it does.

`esu`, `esp`, and `esf` all auto-resolve to the sibling Claude pane in tmux when called with no argument.

---

## Spawning another Claude session

`endless task spawn <id>` dispatches a fresh Claude session onto a target task and pastes a **generated handoff** as its opening input. Use it to delegate independent work without context-switching your own session.

Spawn opens a new tmux window with Claude visible and interactive. tmux is the only delivery surface — Endless does not dispatch headless background agents.

The window is built as three panes: Claude on the **left** at half width and full height (focused when the window opens), `endless session monitor` **top-right**, and a bare `$SHELL` **bottom-right** for ad-hoc `endless` commands. The monitor resizes its own pane to the frame it is rendering on every repaint, capped at 80% of the window height, so the shell keeps the rest of the column; with no rows to show it holds a small fixed block rather than collapsing to a sliver.

**Pane working directories are not the same.** Claude's pane gets the task's **worktree** — that pane is the branch's work. The monitor and shell panes get the **project directory**, because the Python CLI routes its DB from cwd: run from inside a `self_dev` worktree, every ad-hoc `endless` command in the shell pane needs an explicit `--db main` to reach the main database. The monitor pane follows the same rule for consistency, though its own view no longer depends on it — `session-status` pins the main DB regardless of cwd, since session and pane state are machine-scoped rather than project-scoped. The trade-off is that `git`/`just` in the shell pane act on the main checkout, not on the task branch.

Spawn **pre-claims** the task (status → `underway`, per-task worktree created) and runs its pre-flight refusals before launching, so the spawned session always lands in a fully-claimed state and never needs to run `endless task claim` itself. The exception is a `plan` task: spawn creates its worktree and binds the session without claiming, so the task stays `unplanned` until its plan is attached, and the session claims it after approval converts it.

### Per-type handoff variants

The handoff is rendered from a per-type template, chosen from the task's `type`:

- **`todo`** — frames the work around a verify end-state: implement, flip to `unverified`, supply how-to-test.
- **`bugfix`** — leads with "reproduce the bug first, before changing anything."
- **`research`** — findings *are* the deliverable: end-state is `completed` with the conclusions written to the task's outcome, not a code-verify cycle.
- **`epic`** — a coordinator role (see [Coordinator pattern for epics](#coordinator-pattern-for-epics)).
- **`plan`** — plan the task with the user, not implement it: put the open questions in the chat, attach the plan and items with a proposed `--becomes` type, and wait. `task approve` converts the task and sends the session the new type's handoff (see `endless guide tasks/planning`).

Any other or unset type falls back to the `todo` variant.

### The handoff is generated, not authored

There is nothing to write. The handoff is rendered from the per-type template (`handoff/<type>.md.tmpl`) merged with the task's id and title plus runtime context (its worktree and branch). The substantive design lives in the task's `--plan`, which the handoff tells the spawned session to read — so a prompt can no longer drift from the plan.

Inspect the exact text spawn will paste:

```bash
endless task handoff <id>
```

The handoff is deliberately lean — it delegates the workflow rules to `endless guide` rather than restating them. It carries: the spawned task's id and title, the pointers to run `endless guide` and `endless task show <id> --all-fields`, and the drive-to-completion rules (flip to `unverified` with how-to-test; don't `worktree land` without asking, and never remove a worktree; file drive-by work as separate tasks with `--cleans-up <id>`).

To change what every spawned session is told, edit the template — see [Customizing handoff templates](#customizing-handoff-templates). There is no per-task prompt to maintain.

### Claiming into a session that's already running

Spawn is not the only way a session picks up a task. When you run `endless task claim <id>` from inside a session that has been going for a while — a retrofit rather than a fresh dispatch — you get the same type handoff, printed by the claim itself at the end of its output. You don't ask for it and there is nothing to render by hand. It is printed only when an agent ran the claim — a person claiming from a shell gets the next step and nothing more — and never for `--unattended`, which binds no session.

It differs from the spawn text only in its arrival framing, because that is the only thing that actually differs: a spawned session is born inside the task's worktree, whereas a claimed-in one is still wherever it was and has to `/cd` there (the cwd gate refuses write tools until it does), and it arrives carrying planning that belongs in the task's `--plan`, not in the transcript. Everything else — which worktree, the `--db main` routing that implies, one-session-one-task, and the per-type deliverable and terminal-status rules — is rendered from the shared `handoff/_mechanics.tmpl` partials that the per-type spawn templates also pull from, so the two renderings cannot drift.

Inspect it the same way as any other template:

```bash
endless internal template render handoff/claim < vars.json
```

{{if .report_gate}}Every handoff's closing `Final message` line follows one discipline: **write the reply you mean to send, and let the minimizer cut it**. For git state it defers to `endless worktree check`, which prints one line per genuine anomaly and stays silent when the worktree is clean — so a spawned session puts whatever that command prints into its draft and otherwise says nothing about git (a branch ahead of main and the absence of stray files are not anomalies). Beyond git it surfaces state outside endless (CI, services) only when actually in play, plus the how-to-test. Recaps of status, phase and relationships, and confirmations that a problem does not exist, are what the minimizer deletes — a second party applying that judgment is the whole point.
{{else}}Every handoff's closing `Final message` line follows one discipline: **say what your user has to act on, and nothing they did not ask for**. For git state it defers to `endless worktree check`, which prints one line per genuine anomaly and stays silent when the worktree is clean — so a spawned session relays whatever that command prints and otherwise says nothing about git (a branch ahead of main and the absence of stray files are not anomalies). Beyond git it surfaces state outside endless (CI, services) only when actually in play, plus the how-to-test. It does not recap task status, phase or relationships, and does not confirm that a problem does not exist. Where `report_gate` is off there is no second party to apply that judgment, so the handoff states it outright rather than leaving it to be cut.
{{end}}
### A session claims one task for its lifetime

`sessions.task_id` is **write-once**: set when the session claims, then never
cleared and never re-pointed. Work on a different task is a different session.
The column is not bookkeeping — it is the only route back to a session's
transcript, which is where the reasoning behind the work lives.
`endless session goto E-<id> --resume` resolves through it, and a session whose
pointer was cleared reports as one that *never claimed a task*: the transcript
survives, but nothing can find it.

The rule is enforced in the database, not only in the verbs: a
`BEFORE UPDATE OF task_id` trigger aborts any write that changes an already-set
value, including a clear. The verbs refuse first and explain themselves, because
a SQLite abort is not an answer you can act on — but the trigger is what catches
a writer nobody enumerated, which is how the invariant was broken before it
existed.

Three consequences you will meet:

- **`endless task release` is disabled.** Clearing the pointer and then setting
  a new one is a re-point through the back door. The command still exists and
  answers with the invariant rather than vanishing. To stop working a task and
  leave it for someone else, hand it back by status —
  `endless task update <id> --status revisit` — which leaves your session
  reachable.
- **`endless task bind` is first-set-only.** It may fill a session that holds no
  task. It may not move a bound one; it refuses and names what the session
  already holds.

  Bind sets the **ownership record**, not a display field — `sessions.task_id`
  is the write-once column this whole section is about, and the only route back
  to a session's transcript. What it does *not* touch is the task's status, the
  worktree, or the session's **state**: the executor deliberately preserves a
  live state, so binding a task to an idle session leaves it idle and binding to
  a session that is waiting on a person leaves it waiting (which is the point —
  someone else's bind must not erase the fact that a human is being waited on).
  That costs nothing, because a session holding a task is woken to `working` by
  its next hook event anyway.

  So bind is the verb for "this session is that task's owner, and its status
  should not move" — the step before a claim while you and your user work out
  the plan (see **Binding before a claim** in `endless guide tasks`), or a
  settled task you only want to own. To resume *working* a settled task, reopen
  it and claim: `task update <id> --status revisit`, then `task claim <id>`.
  Bind records relation `bound`, not `claimed`; a later claim by the same
  session upgrades it.
- **`endless task reopen` leaves the binding alone.** It changes task state and
  nothing else, so the session that did the work stays reachable afterwards.

The same rule governs confirming a task, which used to clear the pointer
implicitly: it now idles the session without unbinding it.

### `endless task spawn`

```bash
endless task spawn <id>                           # new tmux window
endless task spawn <id> --permission-mode plan    # override the spawned session's permission mode (default: auto)
endless task spawn <id> --model <model>           # pass a --model through to the spawned claude (optional)
endless task spawn <id> --worktree <path>         # cd to <path> instead of the spawn-created worktree
endless task spawn <id> --no-refocus              # open the window without switching to it
endless task spawn <id> --to-last                 # tab position: --to-first (default), --to-last, --to-left, --to-right
endless task spawn <id> --tmux-session <name>     # open in that tmux session instead of your own (refused if none has that name)
```

Placement is where the new window's tab lands among the session's windows.
`--to-first` (the default) puts it before every existing window and
`--to-last` after every one — the true ends, whatever holes the window
numbering has. `--to-left` and `--to-right` put it beside the session's
active window; with `--tmux-session`, that is the named session's active
window. The four are mutually exclusive. `--tmux-session` matches the name
exactly, never as a prefix.

`--reopen` is retired. Reopening settled work in a *fresh* session threw away
the session that did it — the only place its reasoning lives. Reopen in that
session instead: `endless session goto <id> --resume --revisit`.

`--force` is deprecated and will be removed. See **`--force` is going away**
below — it still works for one release, warning as it goes.

Foreground flow:

1. Validates tmux is running (fails otherwise).
2. Refuses if the task is in a done-ish status (`unverified`/`confirmed`/`declined`/`obsolete`/`assumed`/`completed`), or if another live session has already claimed the task. There is no flag that clears the status half: on the reopenable subset (`assumed`/`confirmed`/`completed`) the refusal routes to `session goto <id> --resume --revisit`, because a second session on settled work is rarely what you want, and otherwise it names the reopen-then-spawn route — `task update <id> --status revisit` (or `unplanned`, from `declined`/`obsolete`), then an ordinary spawn. A task with no plan, or with open questions, is refused as well — see **Plans and open questions gate spawning** in `endless guide tasks`.
2. Refuses if **any** session ever claimed the task — live or long since ended. Ownership is read off `sessions.task_id`, which is write-once, so the record survives the claiming session's death. The refusal names that session and routes to `endless session goto <id> --resume`; with several claimants it names the most recent and lists the rest. There is **no** override, and none to reach for — `--force` is deprecated (see below) and never governed this — because a claim cannot be released. To work a task a prior session claimed, resume that session — starting a second one throws away the reasoning that only exists there.
3. **Pre-claims the task**: flips status to `underway` (emitting `task.status_changed`) and creates the per-task worktree at `.endless/worktrees/e-<id>/`.
4. Renders the handoff from the template and writes it to a temp file.
5. Launches Claude as the tmux window's *command* through the `endless-go spawn-window` launcher: the launcher creates a window named `E-NNNN` — the task id and nothing else, since a tab is narrow and the project and title are things you already know — at the spawn-created worktree (or `--worktree <path>`), sets the window variables `@endless_spawned_by`, `@endless_task_id`, `@endless_project_id` in-process **before** exec, then execs `claude --permission-mode auto` with the handoff as its positional prompt argument. The handoff text never touches a command line or the session environment, and there is no send-keys, no readiness sleep, and no plan-mode step.
6. The spawned Claude's `SessionStart` hook binds the session to the task **from its working directory** — the launcher opened the window at the worktree, and `.endless/worktrees/e-NNNN` names the task. No status flip; spawn already did it.

### Primed sessions (`endless task prime`)

A primed session is a task's implementation session started **before anyone
needs it**. It reads the plan and the code, writes what it cannot answer to the
task as open questions, and then **stays live and waits**. When you are ready,
you resume that same session — context loaded, questions already asked — instead
of starting a cold one.

```bash
endless task prime <id>             # read in now, then wait (window opens detached)
endless task prime <id> --model <m> # pass a --model through to claude
```

Two things start one:

- **Attaching a plan** (`unplanned → submitted`) on a project that opted in to
  the `prime` job — see **Prime** in `endless guide reference`. This is the
  normal route; nobody types anything.
- **The no-plan refusal.** `task claim` and `task spawn` refuse a planless task
  and name `task prime` as one way forward. On a task with no plan the session
  **drafts** one, and the draft passes an adversarial challenge before it is
  attached — a one-shot headless model call, so the agent that will implement the
  plan is not also its only reviewer. A refused draft is not attached; the
  session revises it, or asks the question the challenge turned on.

What differs from `task spawn`:

| | `task spawn` | `task prime` |
|---|---|---|
| Status | pre-claims → `underway` | unchanged — still `submitted`/`ready`/`unplanned` |
| Plan gate | refuses without a plan | drafts one (open questions still refuse) |
| Window | takes focus | opens detached |
| Handoff | the type's handoff | the type's handoff, prefixed with *read in, ask, then wait* |

The session ends its read-in with `endless session primed`, which sets its state
to `primed` (◇ in `session list` and `project status`). The `Stop` hook leaves
that state alone, so a primed session sitting quietly for a week is
distinguishable from a hung one. The clause applies only to sessions `task prime`
started — a session you spawn or claim yourself never gets it.

**Resuming.** Switch to the window (`tmux select-window -t E-<id>`, or `session
goto E-<id>`) and type. Your message moves the session back to `working`, and the
hook tells it two things: claim the task now — `task claim` from the session that
already holds the task starts it, flipping it to `underway`, and still refuses
while a question it asked is open — and whether the paths the plan cites still
exist. The plan cannot have drifted behind the session's back (it is the thing
that edits the plan, and anyone else's edit reaches it as a change notice); the
code can, and the drift check names every cited path that is gone.

**Cost.** Each primed session is a live process and a tmux window — comfortable
in the tens. The `prime` job's `cap` bounds how many a project holds at once.

### What binds a session to a task

**The working directory, and nothing else.** A `claude` started inside
`.endless/worktrees/e-NNNN` is bound to task NNNN; a `claude` started anywhere
else — the main checkout included — is bound to nothing until you run `task
claim` or `task bind`, and an unbound session is a normal state.

The window options are **display and lookup state. They never bind.** They feed
the tmux status line's focal task, the window name, `session status`'s
provenance row, and the lookup below. `@endless_task_id` once decided the
binding too, and since nothing ever clears it, a window that outlived its
spawned session handed that task to whatever session started in it next —
permanently, because `sessions.task_id` is write-once. A stale window option is
now merely stale, and `session resume <ref>` rewrites it on the pane it
relaunches in.

Two consequences worth knowing before they surprise you:

- A session started in worktree `e-A` binds to A even when the window still says
  B. The directory wins.
- A session sitting in a task worktree while holding no task will have its
  **writes refused** — `SessionStart` explains it, and Write/Edit are blocked
  until you run `endless task claim E-NNNN` or `endless task bind E-NNNN`.
  Reading and shell commands are never blocked, so the remedy is always
  runnable and you can browse an unclaimed worktree freely. What is refused is
  producing work that would land under no task. Agent-tool subagents and
  background agents are exempt — they are deliberately never bound.

The spawned session can discover its task ID from the tmux window variable:

```bash
tmux show-window-options -v @endless_task_id    # prints the task ID
```

Both resume paths publish the same identity, from the target they resolved:
`session resume` writes `@endless_task_id`, `@endless_project_id` and
`@endless_session_uuid` onto the pane it is about to exec in, and `session goto
<ref> --resume` writes them onto the window it opens. Neither touches
`@endless_spawned_by` — that names the session that *created* the window, and
resume creates none. Before this, a resumed window kept whatever identity it
already held: a different task's, when resume landed in a spawned window, or
none at all, when it landed in a plain recovery shell.

### Recovering a window after a tmux crash

**tmux-resurrect restores the window; it does not restore Endless's claim on
it.** Its save format carries `pane`, `window`, `state` and `grouped_session`
lines — name, index, layout, flags, working directories — and no custom window
options at all. A real save file contains zero `@endless` strings
([tmux-resurrect#577](https://github.com/tmux-plugins/tmux-resurrect/issues/577)
covers custom options generally, and is unanswered upstream — so this is a gap
to work around, not a defect to wait on).

So a restored window comes back looking right and answering wrong: the name
still says `E-NNNN`, while `@endless_task_id` is stale or gone. Only
`@endless_session_uuid` heals itself, on the resumed session's first hook event.

`session resume` refuses such a window twice over — it holds panes besides
yours, and it claims a task that is not the one being resumed. The recovery line
waives one each:

```bash
endless session resume E-NNNN --rebind --no-sibling-panes
```

| Flag                 | Permits                                                  |
|----------------------|----------------------------------------------------------|
| `--rebind`           | the window claims a DIFFERENT task than the resume target |
| `--no-sibling-panes` | the window holds panes besides this one                   |
| `--force`            | this pane holds LIVE work the exec would replace          |

Verbose on purpose. Each flag says exactly what was overridden, so a run that
needed only one does not silently waive the other, and neither of the two new
ones touches `--force`.

**Every window at once.** After a crash, you do not go window by window:

```bash
endless session resume --tmux-session NAME [--dry-run]   # or --all-tmux-sessions
```

Each window whose name is a task id (`E-NNNN`, optionally `*`-marked) is reduced
to one pane at a shell prompt, preferring the one already in the task's
worktree, and `cd <project root> && endless session resume E-NNNN --rebind` is
typed into it (`--review` added when the worktree was dropped after landing). A
window already running Claude, or not named for a task, is skipped. Failures
print in that window's pane, where you will look, and the summary where you ran
the command lists what was dispatched and what was skipped. Focus does not move.

**Why not just `session goto <ref> --resume`?** That was the standing
workaround, and it opens a NEW window — abandoning the restored one along with
the layout and scrollback the restore just recovered. `--no-sibling-panes` takes
the restored window over instead, and still builds the standard layout over the
dead panes: a recovered window should come back looking like a spawned one.

**`--rebind` rewrites the window, never the session.** It sets
`@endless_task_id` and `@endless_project_id` to the resumed target and stops
there. A session's own task binding is written once and never rewritten — the
database enforces that with a trigger, not a convention — and the flag does not
go near it. That is why it is safe, rather than a limitation it works around:
the thing a crash made wrong is the window's claim, while the session's own
binding is either correct or absent, and
[what binds a session to a task](#what-binds-a-session-to-a-task) is the
working directory regardless.

`--rebind` has one refusal of its own: it stops when **another live window still
claims the target task**, naming that window and session. `tmux window ==
Endless task == one or more Claude sessions` holds in series, never in parallel.
Liveness is derived rather than read off a column, so a claim left behind by a
dead session does not block you — which means the check cannot fire in the case
the flag exists for, and catches only misuse.

### `--force` is going away

`--force` on `task claim` spelled **two unrelated decisions**, and its help text
described only one of them:

| What it did                                         | Documented? |
|-----------------------------------------------------|-------------|
| Demote a settled task back to `underway` on re-claim | yes         |
| Claim when no Claude session can be resolved at all  | no          |

`task spawn --force` spelled only the first, so the two verbs also disagreed
about what one flag meant. A single flag spelling two decisions — one of them
invisible, and the two verbs not even agreeing on the count — is why it got
reached for as the answer to "I cannot write", which is neither of them.

Both halves are now named separately:

- **`endless task claim <id> --unattended`** keeps the session half: claim with
  **no** Claude session bound — manual work at a terminal, a plain shell, cron.
  It is not the global `--no-session`, which is about **attribution** (it
  downgrades an event's actor to `system`) and never decides whether a session
  is bound. `--unattended` decides binding; `--no-session` decides attribution;
  neither does the other's job.
- **The settled-status half gets no replacement flag.** Re-claiming settled work
  means reopening it first, which is a status transition that says what it is
  doing and leaves an auditable record — instead of a silent demotion riding a
  flag on an unrelated verb:

  ```bash
  endless task update <id> --status revisit    # or --status unplanned, from declined/obsolete
  endless task claim <id>                      # or: endless task spawn <id>
  ```

  Both refusals name that route. This is the posture `task update --status` and
  the removal refusal already take: there is no `--force`, because `--force` is
  exactly the flag a mistaken caller appends after reading a refusal.

`--force` still works for one release and warns, so nothing breaks mid-cycle.
Then it is deleted — it does **not** survive as an alias for either half, since
an alias that still spells two decisions is the defect.

### Fix a bug in your own landed work

**A bug in work you just landed is not new work.** It is the task you already
did, done wrong. Reopen that task rather than filing a peer beside it:

```bash
endless task update E-<id> --status revisit    # the task that shipped the bug
```

`revisit` is where reopened landed work belongs — the status means "needs
re-evaluation before it can proceed", which covers both a plan that no longer
holds and work that shipped and turned out wrong. `task reopen E-<id>` and
`session goto E-<id> --resume --revisit` land there too, so all three routes
agree.

Why this over filing a new task: a filed task is a standing claim on your
user's attention. It gets read, re-read, and triaged past on every pass through
the backlog, whether or not it is ever worked. Filing the bug you just
introduced does not defer its cost — it converts a small cost now into a
recurring one, and it splits one piece of work across two ledger entries that a
reader has to reassemble.

**Reuse the task's existing worktree.** Landing retains the worktree and its
branch (see [Landing the work](#landing-the-work)), so the reopened task
usually still has one:

```bash
endless worktree for-task <id>                 # path, if it still exists
endless session goto E-<id> --resume --revisit # reopen + resume the session that did the work
endless session resume <ref> --reopen          # worktree was reaped: rebuild it
```

Do **not** create a second worktree for the same task. Two worktrees on one
task means two branches landing the same work.

**Re-verify with the suite that already exists.** The task's
`.endless/tasks/e-<id>/` suite still exists and still applies — it encoded the
acceptance criteria the bug just violated. Re-run it with `endless task verify`,
and extend it with the case that escaped rather than authoring a second suite
beside it. A reopened task is still YOUR task, so the own-task-only refusal
below does not fire on it — that is the case its second condition exists for.

**When a separate task IS right.** The test is whether the discovery is a
*defect in what shipped* or *new work the conversation surfaced*. Reopen for
the first; file for the second. Signals that you are looking at new work: it
changes what the task was supposed to do rather than whether it did it; it
touches code the task never touched; it needs a decision your user has not
made yet. When in doubt, ask — the cost of asking is one message, and the cost
of guessing wrong is either a stranded task or a reopened one that never should
have been.

### Coordinator pattern for epics

Spawning a task whose type is `epic` opens a foreground window for a **coordinator**. The coordinator does **not** implement the epic's work directly — its job is to drive the epic's children through `unplanned` → `ready` → `underway` → `unverified`, dispatching child sessions and reviewing them.

The epic handoff injects a breakdown of the children's current states and names the operational mode that breakdown implies:

| Children state        | Coordinator's mode                                   |
|-----------------------|------------------------------------------------------|
| Zero children         | drive decomposition — break the epic into child tasks |
| All `unplanned`      | planning orchestrator — get each child a plan         |
| All `ready`           | dispatcher — spawn children to implement              |
| All `underway`     | observe — sessions are working; monitor and unblock   |
| All terminal          | ask whether to reopen anything or close the epic      |
| Mixed                 | surface the breakdown and ask what to do next         |

(Terminal = `confirmed`/`assumed`/`completed`/`declined`/`obsolete`, collapsed into one bucket.)

### Customizing handoff templates

The handoff templates ship embedded in the `endless-go` binary. The first time a template renders in a consumer project, its embedded copy is **materialized** per-file to `<project_root>/.endless/templates/handoff/<type>.md.tmpl` and auto-committed, so the on-disk file is tracked and editable.

The set is: one wrapper per task type (`todo`, `bugfix`, `research`, `epic`, `brainstorm`, `plan`), the `claim` wrapper for claiming into a running session, `respawn` for a reopened task, and two shared partials the wrappers pull from — `_close.tmpl` (the closing `Final message` discipline) and `_mechanics.tmpl` (the type mechanics both the spawn and claim renderings must agree on). Edit a shared partial to change a line everywhere at once; edit a wrapper to change one context's framing.

- **Customize project-wide:** edit the materialized `.tmpl` file and commit it.
- **Restore the default:** delete the materialized file — the embedded version renders again on the next spawn (and re-materializes).
- **Per-developer override (not committed):** create `<project_root>/.endless/templates/handoff/<type>.md.local.tmpl`. The lookup order is `.local.tmpl` → committed `.tmpl` → embedded, so a `.local.tmpl` wins. Add `*.local.tmpl` to your `.gitignore` so personal overrides don't get committed by accident — Endless does not modify `.gitignore` for you.

To debug-render any template from JSON variables on stdin:

```bash
echo '{"task_id":"E-NNN","title":"…"}' | endless internal template render handoff/task
endless internal template render handoff/epic --project <name> < vars.json
```

(Self-dev projects render straight from the embedded source without materializing, to avoid an untracked on-disk copy shadowing the committed template.)

> **Note:** Much of this orchestration (return paths, completion-pressure, status display) is being absorbed by the `endless tmux` integration over time.

---

## Verification suites & the one-command handoff

How a task proves itself before it lands, and how a session hands that proof back without burying you in instructions.

### One suite per task

Every task carries **one verification suite** — a single, self-contained proof that the change does what it claims. It is a manifest, `.endless/tasks/e-<id>/verify.toml`: a list of `[[check]]` entries the runner executes and merges into one report. Write the checks in this order:

1. **The project's native tests first**, as a fail-fast check, so the one command is a complete proof for that task **at land time**. A `gotest` or `pytest` check names the tests (`tests`, optionally scoped by `paths`), and Endless runs the tool and reads its results. Any other runner takes a literal `command` that prints TAP.
2. **`sh` checks for everything no native test covers**: one shell command each, run at the worktree root (or the check's `dir`). Exit `0` passes; anything else fails.

In a worktree holding a Go module, every run begins with one built-in row per module, `go.mod is tidy without go.work`, ahead of the suite's own checks: `go mod tidy -diff` under `GOWORK=off`, so a `go.mod` the worktree's `go.work` lets build but the main checkout refuses fails here, not on main after the land — `.endless/tasks/CLAUDE.md` has what it checks and the remedy. The row runs after `setup`, with the suite's `env`, so a setup step can build what it reads, such as a file `GOPROXY` serving versions that exist only once the task lands.

```toml
schema = 1
task   = "E-101"

[[check]]
name   = "unit tests"
runner = "gotest"
paths  = ["./internal/thing/..."]

[[check]]
name     = "--help says enabled defaults off"
sh       = "the-thing --help"
contains = "enabled defaults OFF"

[[check]]
name = "the old config file is gone"
sh   = "test ! -e old.conf"
```

| Key | On | What it does |
|-----|----|--------------|
| `name` | any check | Labels the check: the summary line, and `labels.check` on every test it reports. An unnamed `sh` check is named by its command. |
| `sh` | an `sh` check | The command, run with `sh -c`. It stands alone: `runner`, `command`, `tests`, `paths` and `format` are refused beside it. |
| `powershell` | a shell check | The same check written for Windows PowerShell, which a target whose shell is PowerShell runs instead of `sh`. A check may carry `sh`, `powershell` or both; the matchers apply to whichever runs. See **Where a suite runs** below. |
| `contains` / `not_contains` | an `sh` check | Its stdout must (not) contain this text. |
| `equals` | an `sh` check | Its stdout must equal this, trailing newlines ignored as `$(...)` ignores them. `equals = ""` means no output. |
| `dir` | any check | The directory the check runs in, relative to the worktree root, for tests in a nested module or subproject (its own `go.mod`, `pyproject.toml`, `package.json`). `paths` resolve against it, and a `pytest` check's suites carry it as a prefix so two subprojects' `tests/test_x.py` stay distinct. Absolute, outside the root (through `..` or a symlink), or missing refuses the suite. Setup and teardown stay at the root. |
| `env` | top level (a `[env]` table) | Environment variables for `setup`, every check, `teardown` and the built-in go.mod rows. Values expand `$VAR`/`${VAR}` against the run's environment, so `$HOME` is the isolated HOME and `$ENDLESS_VERIFY_DIR` the suite directory. The project-level `.endless/verify.toml` may set it too; the task's value wins per key. `HOME`, `XDG_CONFIG_HOME` and `ENDLESS_*` keys refuse the suite. |
| `as = "agent"`, `tmux = true` | any check | Run it with the agent's environment, or in a fixture tmux pane (see below). Local target only. |
| `setup` / `teardown` | top level | Commands run before the checks and after them (always). A list of strings is `sh`; a table keyed by shell gives each shell its own, e.g. `setup = { sh = ["just build"], powershell = ["go build ./..."] }`. The project-level `.endless/verify.toml` may set them too; its steps run first. |
| `targets` | top level | Where the suite runs: see **Where a suite runs**. |

The matchers read stdout only; add `2>&1` to the command to match stderr. A failing `sh` check reports why — the exit code, or the matcher's expected value — with the command's stdout and stderr, both under its summary line and in the report.

The runner still runs the endless repo's legacy form:

| Form | File | What it is |
|------|------|------------|
| Manifest | `verify.toml` | The suite form. Every new suite is one. |
| Script | `verify.sh` | The endless repo's **legacy** form: a bash suite that sources `.endless/tasks/_harness.sh`, which only that repo has. Existing script suites keep running; write no new one. `_harness.sh`'s header documents it. |

A task carries one or the other; during a conversion it may hold both, and the manifest wins.

The **runner** provides the isolation — a per-run temp `HOME` and `XDG_CONFIG_HOME`, so a suite cannot read or pollute your real config or the main database. A suite that additionally builds its own throwaway fixture dir is belt-and-braces, not a requirement.

A repo with a nested Go module runs its tests where they live, keeping per-test results rather than falling back to `sh = "cd dtx && go test ./..."`:

```toml
[[check]]
name   = "dtx unit tests"
runner = "gotest"
dir    = "dtx"
paths  = ["./..."]
```

### Where a suite runs

A suite runs on every **target** it declares, in parallel, from one `endless task verify`. `local` is the machine running the verify. Any other name is a remote host, reached over SSH, that each user maps to their own SSH destination:

```toml
# .endless/verify.toml — the project's default for every task
schema  = 1
targets = ["local", "windows"]
```

```json
// ~/.config/endless/config.json — this user's machine only
{"verify": {"targets": {"windows": "tester@wintest.home"}}}
```

- **Targets** come from the task's `verify.toml` when it sets `targets`, else the project-level `.endless/verify.toml`, else `["local"]` — so a suite that names none runs exactly where it always did. A task's list replaces the project's.
- **A remote target** gets the tested commit (`git archive` of HEAD into a fresh directory under the host's login directory, `.endless-remote/<project>/e-<id>-<timestamp>`), runs `setup`, the checks and `teardown` there, and removes the directory afterwards unless `--keep`. The runner stays here: results are normalized, merged and recorded on this machine, and nothing from Endless is installed on the host. The host needs `sshd`, `tar`, the project's toolchain, and Windows PowerShell or a POSIX `sh`. Every connection uses `ssh -o BatchMode=yes`, so your SSH config, keys and agent apply, and a host you have never connected to is refused until you `ssh` to it once by hand.
- **Shells.** A Windows host is driven through PowerShell, everything else through `sh`. A `gotest` or `pytest` check with a `tests`/`paths` selection runs on either as written. An `sh` check, a literal `command`, and `setup`/`teardown` steps are `sh` syntax; give them a `powershell` form for a PowerShell target. A run is refused before anything executes while any check, setup or teardown has no form for a target's shell, so a pass means every check ran on every target. `[env]` values expand against each host's own environment, so `$HOME` on a remote target is that host's.
- **Only `local`** gets the isolated HOME/XDG, a fresh sandbox, the private tmux server, `as = "agent"`, `tmux = true` and the built-in go.mod rows.
- **A declared target with no mapping** refuses the run. `--bypass <target>[,<target>]` skips targets — to run without a host you do not have, or to iterate on a subset — and a run that bypasses any never moves the task's status.
- **Status follows the whole run.** A run by the user that executes every declared target and passes on all of them moves the task to `unlanded`; a failing target moves an `unlanded` task back to `unverified`. A target that cannot finish — an unreachable host, a failing setup step — is a refusal, not a failure, and moves nothing.
- **Reports.** Each target's report is recorded on main as `verify-<timestamp>-<sha>-<target>.ctrf.json`; a suite that declares only `local` keeps the `verify-<timestamp>-<sha>.ctrf.json` name.

### Running one: `endless task verify`

```bash
endless task verify            # this session's task, or the worktree you are in
endless task verify E-<id>     # a named task
```

This is the only front door, and it is the front door for both forms — which is the point: the command a session hands back is identical whether the suite is a script today or a manifest later.

**It is sufficient on its own — no `cd` first, and nothing to remember.** With no id it takes the session's active task, falling back to the task whose worktree you are standing in (the same two sources `just land` uses, and the second needs no database, so it works outside tmux and in a self-dev worktree with no `--db`). Having resolved the task it runs the suite **in that task's worktree**, because a suite is a pre-land gate and has to prove the candidate tree — asking from the main checkout would otherwise run main's copy against code the task hasn't landed.

The runner exports `ENDLESS_VERIFY_TASK` (the id) and `ENDLESS_VERIFY_DIR` (the suite's own directory — read files you ship beside a suite from here rather than typing the path) into the suite's environment. It runs a legacy `verify.sh` from a copy taken when the run starts, so an edit to the suite mid-run cannot break a run in progress.

**Every check runs as a person, whoever starts the run.** The runner strips the caller's identity — the agent harness's variables (`CLAUDECODE`, `CLAUDE_*`, `AI_AGENT`, `__CFBundleIdentifier`), `ENDLESS_AUDIENCE`, `ENDLESS_SESSION_ID`, `TMUX`, `TMUX_PANE` — and gives the run a private, empty tmux server (`TMUX_TMPDIR`), killed afterwards, so no check reaches the user's live sessions. A suite therefore gives you and the user the same verdict. Test both sides where they differ: give a check of the agent's experience `as = "agent"`, and a check that needs to sit in a tmux pane `tmux = true` (a fixture pane on the private server); they combine. A legacy script suite says the same with `as_agent` and `with_tmux`. Never read identity from the caller or hand-roll a strip — in zsh, `env $VARS cmd` does not word-split, so such a strip silently does nothing. See `.endless/tasks/CLAUDE.md`.

**Commit before you verify.** Every run is refused, before anything executes, while the worktree has uncommitted changes — anything `git status` lists other than Endless's own `.endless/verbs.jsonl` and `.endless/db-ledger/`. The refusal lists them. This is what makes a run's record name exactly the code it tested.

**Every passing run is recorded on main.** The runner writes each run's merged [CTRF](https://ctrf.io) report to the user cache as a new file, never overwriting an earlier one. When the run passes, `task verify` **moves** that report onto the main checkout as `.endless/tasks/e-<id>/verify-<UTC timestamp>-<short sha>.ctrf.json`, commits it there as a commit of its own (`Endless: verify E-<id> <filename>`), and deletes the task's earlier reports from the cache. A failing run's report stays in the cache for diagnosis until the task passes. Either way, one `CTRF:` line names where that run's report ended up. If a passing run's report cannot be moved or committed, the command fails even though the suite passed, naming where the report now sits — the run is not recorded, and that is not to be papered over. Committed reports are kept forever; any CTRF-aware tool can read a task's history from them.

Running a `verify.sh` directly is not a shortcut, it is a different (and worse) thing: it skips the isolation, and it skips the check that the suite is yours. Every suite refuses a direct run and names the command to use instead.

**The runner refuses another task's landed suite.** Ask it for a suite that has landed and is not the task you are working on — not your session's task, and not the task whose worktree you are standing in — and it exits non-zero without running anything, naming what to run instead. Both halves of that condition matter: a task that landed and was then *reopened* is still your task, so re-verifying and re-landing your own work is untouched.

> Inside Endless's own checkout, `just verify [E-NNNN]` is a shorthand for `endless task verify`, run in the task's worktree. It names no database, so the pass is recorded in main, where `worktree land` reads it. A branch that changes the verify machinery tests its own candidate runner from inside its suite, by driving `bin/endless-go verify` against a fixture project.

### A verify suite is a land-time gate, not a standing regression suite

A verify suite proves *one* task before it lands. Running it is a **one-shot, land-time gate**: whether it still runs — or passes — after that task lands is undefined, and nothing re-runs it for you. It is not the project's regression suite. So:

- **Don't run another task's already-landed verify suite** to check your work. A failure in it after land is meaningless — its fixtures and assertions were pinned to that task's moment, and the code around it has since moved on. This is refused rather than asked, by three things that cover each other: the runner turns down a foreign landed suite, each suite refuses a direct run from inside itself, and a **PreToolUse gate** refuses one an agent reaches for some other way. A glob over the suite directory is the same mistake at scale, and gets the same refusal at the first foreign suite.
- **Don't edit a landed task's verify suite.** It records what was true when that task landed; retrofitting it to a later change rewrites that history. If your change alters a string or behavior a landed suite asserted, leave the suite alone. The same **PreToolUse gate** refuses a write anywhere inside a landed task's suite directory — which is also what keeps the in-file refusal above from being edited out.
- **Coverage that must survive belongs in the project's own test suite** (what `just test` / `go test` exercises), not only in a verify suite. If a verify suite is the *only* place a behavior is checked, that behavior is unprotected the moment the task lands — mirror it into the durable suite.

The same rules sit in `.endless/tasks/CLAUDE.md`, at the point of contact, and the runner's refusals point there.

### The one-command handoff contract

This is the load-bearing policy. When a session hands a finished task back for verification, it must:

1. **Run the project-wide regression itself** — the full test suite, lint, build — and **report the outcome in prose.** Never hand the user a list of commands to run to check the work; the session runs them and states the result.
2. **Hand the user exactly ONE verification command** — `esu && endless task verify` — and nothing more.
3. **Fold the task's own tests into that one suite** as a fail-fast check, so the single command is a complete proof.
4. **Never enumerate a manual checklist.** No "to test: run A, then B, then check C." One command, or nothing.

The point is that verification is *dense*: one line the user runs, one prose sentence on regression, done. A handoff that lists five things to try by hand has failed the contract even if every item is correct.

### Forthcoming

The runnability modes (how a suite declares what substrate it can run against) and the sandbox tier ladder are still in progress. Until they ship, a suite runs at Tier 0 — a temp working dir plus an isolated `HOME`/`XDG_CONFIG_HOME` — and a manifest that declares `needs` or `seed` fails loudly rather than running something weaker than it asked for.
