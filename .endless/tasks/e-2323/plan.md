# Plan: declare task-type properties in one table

## The table

`internal/tasktype` gains a `Properties` struct and one slice of struct literals, one entry per type, that is the only place a type's properties are written. `AutoSpawnable`, `Lands`, `PlanTarget`, `RequiresVerifySuite` and `SettlesOnLand` stop being per-method `switch` blocks and read from that slice (or derive from it). `String`, `Label`, `Letter` and `Parse` stay as they are: they identify a type rather than describe its behavior.

The eight properties the task description names, each a typed value (Go typed const, explicit numbers, with `String()`), and their values for the seven existing types:

| property | todo | bugfix | release | epic | research | brainstorm | plan |
|---|---|---|---|---|---|---|---|
| deliverable | landed | landed | landed | descendants | outcome | outcome | none |
| isolation | project worktree | ← | ← | ← | ← | ← | ← |
| default database | sandbox | ← | ← | ← | ← | ← | ← |
| interaction | plan-driven | plan-driven | plan-driven | collaborative | collaborative | collaborative | collaborative |
| branch pattern | `task/{id}` | ← | ← | ← | ← | ← | ← |
| retention | merge | merge | merge | merge | nothing | nothing | nothing |
| done signal | unverified | unverified | unverified | none (derived status) | unreviewed | unreviewed | none |
| acceptance | confirmed/assumed | ← | ← | completed | completed | completed | none |

- `descendants` is a new deliverable value: an epic delivers its descendants' work, which is how `session status` already judges it.
- `sandbox` means "the per-worktree sandbox database where self-dev is on, otherwise main", which is today's behavior for every type.
- `artifact` is not declared here; E-2326 adds it with the types that use it.

Derived, not declared (Q2-B):
- `Lands()` = retention is not `nothing`.
- `SettlesOnLand()` = done signal is `unverified` (the verification lane). An epic lands but does not settle, as today.
- The lane (`verification`, `review`, `direct`, none) is derived from done signal and acceptance; `taskstatus/transitions.go` builds its `implementation`, `review` and `direct` type lists from it instead of naming types.

Still declared, because none of the eight expresses them: `AutoSpawnable`, `PlanTarget`, `RequiresVerifySuite` (a release lands through the verification lane yet needs no suite). Where an existing check needs a fact none of the above expresses (for example "this task converts to another type on approval", "this type may ship in a release", "this type collects shipped tasks", "a standalone task of this type needs a justification", "this type must itemize its plan"), it becomes a declared property named for what it means, never for the types that have it.

## The SQL mirror (Q3-A)

A migration (next number after 00034) adds a `task_types` column for every property, declared or derived, and `seeds.sql`/`schema.sql` carry the values. `VerifyIntegrity` compares every column with the Go table, driven by one list of (column, accessor) pairs so a new property is one entry there. SQL that branches on `tt.slug = 'epic'` (the reaper's query, `session_gate.go`, the epic-ancestor lookup in `executor.go`, `epic_derivation.go`) filters on the property column instead.

## Python

`endless-go task-type`, modelled on `endless-go task-status`, with verbs `get <property> <slug>` (the value), `has <property> <value> <slug>` (exit 0/1), `with <property> <value>` (slugs, one per line) and `sql-list <property> <value>`. A new `src/endless/task_types.py` is a pass-through client in the style of `statuses.py`: no vocabulary, no caching, fails closed. Every Python type tuple and type-name comparison — `_JUSTIFIABLE_TYPES`, `_OUTCOME_REQUIRED_TYPES`, `_FRAMING_SUFFICES_TYPES`, `_TYPE_FORBIDDEN_STATUSES`, `_PLAN_TARGET_TYPES`/`PLAN_TARGET_TYPES`, `JOINING_TYPES`, and the inline `== "plan"`, `== "research"`, `== "epic"`, `== "release"` checks in `task_cmd.py`, `cli.py` and `releases.py` — asks that client instead. Click `--type`/`--becomes` choices come from `with`/the full list rather than a literal tuple.

## Go call sites

`monitor/session_status.go` `HasWorkProduct`, `taskrow.IsShipped`, `monitor/reap_worktrees.go`, `projectstatuscmd/render.go`, `planitem.ItemizedTypes`, `events/executor.go` (becomes-only-on-plan), `events/correction.go` (epic checks), `taskstatus/transitions.go`, and `worktreecmd/verify_state.go` read properties. Claim's worktree creation, the sandbox default and the `task/NNNN` branch name read isolation, default database and branch pattern, so E-2325/E-2326 change values, not call sites.

Left alone because they identify or default a type rather than branch on it: `Parse`/`String`/`Label`/`Letter`, the projector's legacy-slug replay rule, defaulting a missing type to `todo`, triage filing `--type bugfix`, and handoff templates chosen by slug.

## Guard

A Go test walks the non-test Go files outside `internal/tasktype` and fails on a comparison or `case` against a `tasktype.TaskType*` constant, its `String()`, or a task-type slug literal, with an explicit allow-list for the identity/default sites above.
