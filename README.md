_**NOTE**: This is still pre-Alpha, so if you are interested in trying it you can contact me at mike at newclarity.net and I will put you on the list to notify when it is ready for you to try._

# Manage endless Claude Code sessions w/o going insane

Endless lets one developer run many Claude Code sessions at once — each tracked by
an Endless "task" and with its own Git worktree and its own config/DB sandbox, so
nothing collides. You have Claude file a task, collaborate on a plan, then spawn the
plan into a new Claude session.

Then, when Claude has finished implementation it hands back a runnable verification
script for you to check and then merge the branch back into the main Git branch. A
live session monitor view shows every session at a glance.

This is all built on plain Git and an append-only ledger. You collaborate with
others on any project simply by pushing and pulling commits and allowing Endless to
orchestrate the rest.

Endless is in active development — expect rough edges, expect change. Honest
feedback on friction is welcome: when something is wrong or surprising, say so.

## Prerequisites

Endless drives a toolchain rather than replacing it. Install these and have them on
your `PATH` before building:

- **[git](https://git-scm.com/)** and **[tmux](https://github.com/tmux/tmux)** — tmux is
  required at runtime, not just for the layout below: `spawn`, session navigation, and
  inter-session messaging all refuse to run without it.
- **[just](https://github.com/casey/just)** — the command runner used for build/install.
- **[Go](https://go.dev/) 1.26+** — builds the Go binaries.
- **[uv](https://github.com/astral-sh/uv)** with **[Python](https://www.python.org/) 3.12+** — runs and installs the Python CLI.
- **[sqlite3](https://www.sqlite.org/)** and **[jq](https://jqlang.org/)** — used by tooling and the verification scripts.

Endless does not yet install these for you; wiring up prerequisite setup that
respects your existing package manager (Homebrew, asdf/mise, system packages, …) is
planned.

## Install

```bash
just install
```

This builds the Go binaries to `./bin/`, symlinks them to `/usr/local/bin/`, and
installs the Python CLI via `uv tool`.

To build without installing, or to run the tests:

```bash
just build    # Go binaries
just test     # run Python tests
```

Endless depends on a [fork of `modelcontextprotocol/go-sdk`](https://github.com/mikeschinkel/go-mcp-sdk/tree/send-notification) via a `replace` directive in `go.mod`, pending upstream merge of [PR #844](https://github.com/modelcontextprotocol/go-sdk/pull/844). If `go mod tidy` fails with a `sum.golang.org` 404, set `GOPRIVATE` once to bypass the public checksum database for the fork:

```bash
go env -w GOPRIVATE=github.com/mikeschinkel/*
```

## Getting started

Point Endless at a project, give it a task, and work that task in its own session.

```bash
# 1. Register the current directory as a project (auto-detect metadata).
cd ~/Projects/myapp
endless project register --infer

# 2. Add a task.
endless task add "Build the login flow" --description "Email + password auth"

# 3. See your tasks — the full list, or just the most recently touched.
endless task list
endless task recent

# 4. Read one task in detail.
endless task show E-123

# 5. Spawn a task into its own Claude session — its own tmux window, git
#    worktree, and sandbox, with a generated handoff as the opening prompt.
endless task spawn E-123
```

### Watching your sessions

```bash
endless session status     # one-shot snapshot of the current session's focal task
endless session monitor    # the same view kept live, like `top`; Ctrl-C to exit
```

### Working layout

Endless is meant to be driven from tmux. The layout we use is a single window split
into three panes:

- **Left** — your Claude Code session, doing the work.
- **Top right** — `endless session monitor`, redrawing as your sessions change state
  so you can watch every session at a glance.
- **Bottom right** — a free shell for ad-hoc `endless` commands.

`endless task spawn` opens each task's session in its own tmux window and builds
this three-pane layout for you — you land in the Claude pane with the monitor
already running beside it. The monitor keeps its pane exactly as tall as the rows
it has to show, so the shell below it gets everything left over. Shipping the tmux
configuration Endless needs alongside the repo is still in progress.

### Exploring the CLI

Every command and subcommand self-documents with `--help`:

```bash
endless --help
endless task --help
endless task spawn --help
```

## Task lifecycle

Every task moves through a small set of statuses. A task filed without a plan starts
`unplanned`; one filed with a plan starts `submitted`, and attaching a plan later moves
an `unplanned` task there too. From there a human may run `endless task approve` to
reach `ready`, which records that they reviewed the plan. Approval is optional: it is
not what spawn or claim check, so a `submitted` task can be spawned as it stands.

A plan is required before work starts: `endless task claim` and `endless task spawn`
refuse a task with no plan, or with open questions still waiting on a person. Filing
stays cheap — a task with no plan simply parks until someone plans it.

<!-- BEGIN canonical:docs/status-lifecycle.mmd — edit the canonical file, then re-sync; do not hand-edit here -->
```mermaid
%% Canonical task status lifecycle.
%%
%% GENERATED, in part. The states and edges below are rendered from the
%% transition table in internal/taskstatus/transitions.go — the table is the
%% source of truth, this picture is its artifact. Do not hand-edit inside the
%% BEGIN/END generated markers; edit the Go table and run `just lifecycle-index`.
%% `just lifecycle-check` exits non-zero when the committed artifact has drifted,
%% and `just test` asserts the same thing, so a table edited without
%% regenerating fails the suite rather than shipping a picture that lies.
%%
%% This preamble is hand-written and survives regeneration, the same split
%% `just guide-index` uses for docs/guide/index.md.
%%
%% Embedded byte-identically in README.md and docs/guide/index.md between
%% <!-- BEGIN canonical:docs/status-lifecycle.mmd --> / <!-- END ... --> markers;
%% `just lifecycle-index` rewrites those copies too, and
%% tests/test_status_lifecycle_sync.py asserts all three stay in step.
%%
%% Two things this diagram deliberately does not draw:
%%   - Blocking. It is the `blocked_by` relation, computed from the blocker's
%%     own status, never a state a task sits in. There is no `blocked` status.
%%   - Epic status. It is derived from an epic's children and written directly,
%%     so an epic can arrive at any of its ladder's statuses from any other.
%%     Drawing that would be drawing the derivation algorithm, not a lifecycle.
%%
%% BEGIN generated: rendered from internal/taskstatus/transitions.go
stateDiagram-v2
    [*] --> unplanned
    [*] --> submitted

    %% Planning and review — approval records that the user reviewed the plan
    unplanned --> submitted: agent submits — plan attached
    submitted --> ready: user approves
    submitted --> unplanned: user sends back — the plan is not sufficient
    revisit --> submitted: agent re-submits

    %% Re-plan — a material plan edit on a reviewed task drops its approval
    ready --> submitted: system resets on a material plan edit

    %% Claiming — `task claim` and `task spawn` promote any of these in place
    ready --> underway: session claims
    submitted --> underway: session claims
    unplanned --> underway: session claims
    revisit --> underway: session claims

    %% Implementation lane — work whose deliverable is testable behavior
    underway --> unverified: session reports implementation done (todo/bugfix/release)
    unverified --> confirmed: user verifies (todo/bugfix/release)
    unverified --> assumed: agent believes done, verify on use (todo/bugfix/release)
    underway --> confirmed: user verifies work still in flight (todo/bugfix/release)
    underway --> assumed: agent believes done, verify on use (todo/bugfix/release)

    %% Landing — a passing user verify unlocks the land, and the land settles it
    unverified --> unlanded: user passes verify in their own context (todo/bugfix/release)
    unlanded --> assumed: user lands the work (todo/bugfix/release; delivery land)
    unlanded --> unverified: system resets when the branch moves past the passed commit, or a later user verify fails (todo/bugfix/release)

    %% Post-land — a land with post-land items open holds the task until they settle
    unlanded --> landed: user lands the work with post-land items open (todo/bugfix/release; delivery land)
    landed --> assumed: system settles when no post-land item is open (todo/bugfix/release)
    landed --> underway: user approves a reopen for code the post-land work needs (todo/bugfix/release)

    %% Submitting — work delivered outside Endless waits on whoever merges it
    unlanded --> awaiting: user submits the work (todo/bugfix/release; delivery pr/upstream)
    awaiting --> underway: system records a review asking for changes (todo/bugfix/release; delivery pr/upstream)
    awaiting --> merged: system records the merge (todo/bugfix/release; delivery pr/upstream)
    awaiting --> declined: system records a close without merge (todo/bugfix/release; delivery pr/upstream)

    %% Findings lane — work whose deliverable IS the outcome text
    underway --> unreviewed: agent delivers the findings as an outcome (research/brainstorm)
    ready --> unreviewed: agent delivers the findings as an outcome (research/brainstorm)
    unreviewed --> completed: user reads the outcome and accepts it (research/brainstorm)
    underway --> completed: agent delivers the findings as an outcome (epic)
    ready --> completed: agent delivers the findings as an outcome (epic)

    %% Reopening — the work is not settled after all
    unplanned --> revisit: agent reopens — needs re-evaluation
    submitted --> revisit: agent reopens — needs re-evaluation
    ready --> revisit: agent reopens — needs re-evaluation
    underway --> revisit: session hands the task back
    unverified --> revisit: user reopens — verification failed
    unlanded --> revisit: user reopens — the verified work is wrong after all
    landed --> revisit: user reopens — landed work found wrong
    awaiting --> revisit: user reopens — the submitted work is wrong after all
    unreviewed --> revisit: user reopens — the outcome needs more work
    confirmed --> revisit: user reopens — finished work found wrong
    assumed --> revisit: user reopens — finished work found wrong
    merged --> revisit: user reopens — finished work found wrong
    completed --> revisit: user reopens — finished work found wrong

    %% Declining — an active decision not to do (or not to keep) the work
    unplanned --> declined: user declines
    submitted --> declined: user declines
    ready --> declined: user declines
    underway --> declined: user declines
    revisit --> declined: user declines
    unverified --> declined: user declines — the reported work is not being kept
    unlanded --> declined: user declines — the reported work is not being kept
    landed --> declined: user declines — the reported work is not being kept
    unreviewed --> declined: user declines — the reported work is not being kept
    confirmed --> declined: user declines — the reported work is not being kept
    assumed --> declined: user declines — the reported work is not being kept
    merged --> declined: user declines — the reported work is not being kept
    completed --> declined: user declines — the reported work is not being kept

    %% Obsoleting — no longer needed, and nothing replaced it
    unplanned --> obsolete: user retires — it no longer needs doing
    submitted --> obsolete: user retires — it no longer needs doing
    ready --> obsolete: user retires — it no longer needs doing
    underway --> obsolete: user retires — it no longer needs doing
    revisit --> obsolete: user retires — it no longer needs doing
    unverified --> obsolete: user retires — the reported work is no longer in use
    unlanded --> obsolete: user retires — the reported work is no longer in use
    landed --> obsolete: user retires — the reported work is no longer in use
    awaiting --> obsolete: user retires — the reported work is no longer in use
    unreviewed --> obsolete: user retires — the reported work is no longer in use
    confirmed --> obsolete: user retires — the reported work is no longer in use
    assumed --> obsolete: user retires — the reported work is no longer in use
    merged --> obsolete: user retires — the reported work is no longer in use
    completed --> obsolete: user retires — the reported work is no longer in use

    %% Superseding — something else took the work over
    unplanned --> superseded: user supersedes — another task took it over
    submitted --> superseded: user supersedes — another task took it over
    ready --> superseded: user supersedes — another task took it over
    underway --> superseded: user supersedes — another task took it over
    revisit --> superseded: user supersedes — another task took it over
    landed --> superseded: user supersedes — another task took it over
    awaiting --> superseded: user supersedes — another task took it over

    %% Reversal — reconsidering an abandonment decision
    declined --> unplanned: user reconsiders
    obsolete --> unplanned: user reconsiders
    superseded --> unplanned: user reconsiders
    declined --> submitted: user reconsiders a task that has a plan
    obsolete --> submitted: user reconsiders a task that has a plan
    superseded --> submitted: user reconsiders a task that has a plan

    %% Terminal — the work is over, one way or another
    confirmed --> [*]
    assumed --> [*]
    merged --> [*]
    completed --> [*]
    declined --> [*]
    obsolete --> [*]
    superseded --> [*]
%% END generated
```
<!-- END canonical:docs/status-lifecycle.mmd -->

## Roadmap & vision

- [`ROADMAP.md`](ROADMAP.md) — what exists today versus what's planned, for anyone
  who wants to use, suggest improvements for, or contribute to Endless.
- [`VISION.md`](VISION.md) — the envisioned end state: what we imagine Endless
  becoming.
