# Analysis

Context: there were about 40 type-name checks across Go and Python. Each one repeats in code a fact the type should declare. When a type is added (as release and plan were recently), every check has to be found and updated by hand. ED-1623 (accepted) rules this out: code branches on what a kind declares, never on which kind it is.

## Answered in planning (Mike accepted the recommendations)

- **Q1: all eight named properties are declared now, each with values for the existing types.** The code that currently assumes a value (every claim makes a worktree, the sandbox database is the default, branches are `task/NNNN`) is routed through the matching property. The alternative was to declare only the properties existing checks already branch on. That would have left E-2325, E-2326 and E-2328 each extending the table piecemeal, and the model would never be visible in one place. The cost of declaring them now: isolation, default database and branch pattern each have a single value until a sibling task adds a second.
- **Q2: derive `lands` and `settles_on_land` rather than declaring them twice.** One declaration per fact means two declarations can never contradict each other. Epics keep landing because their retention is `merge`. `requires_verify_suite` stays declared because none of the eight properties expresses it: a release goes through the verification lane but needs no suite.
- **Q3: every property gets a `task_types` column, mirrored from the Go table.** SQL can then filter on any property, and the reaper's `slug = 'epic'` becomes a property test. Rejected: mirroring only the properties some query uses (the column set would reflect history, not the model), and making SQL the source of truth (`Parse`/`String` would need the database, and new types still need code).

## Decided without asking

- **The Go table is one slice of struct literals.** This follows the existing pattern: the Go code is the source, the SQL mirrors it, and `VerifyIntegrity` checks the two agree. ED-1506, which describes that pattern, is still only proposed, so the pattern rests on current practice, not on ED-1506.
- **Python gets type properties through `endless-go task-type`,** mirroring `statuses.py` and `endless-go task-status`. The project rules forbid new SQLite access in Python, and keeping a copy of the table in Python would recreate the drift this task removes.
- **`_FRAMING_SUFFICES_TYPES` is exactly the collaborative set** {research, brainstorm, epic, plan}, so it maps onto the interaction property without adding a new one.
- **Identity sites stay keyed by type:** `Parse`, `String`, `Label`, `Letter`, the projector's legacy replay rule, defaults, and per-type handoff templates. They name a type; they don't stand in for a property.
- **No Python guard test.** Python is transitional, and type slugs collide with content-field names (`"plan"`), so a grep-based guard would be noisy.

## Changed during implementation (Mike)

- **Branch pattern and default database are removed from the table.** They came from the E-2230 synthesis, not from Mike, and nothing justified them. `task/NNNN` works for every type, since a task's type is on its row (ED-1587 stands). Which database a command defaults to depends on whether the session is developing and testing code, not on the task's type. Mike also noted that main-vs-sandbox handling has caused repeated bugs, so this task leaves `--db` resolution alone. E-2325 and E-2326 carry notes that their framing on these two points is open, not agreed scope.
