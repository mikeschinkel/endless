Answers from Mike in the planning session (2026-11-29/30):

- Q1, no `--type` and no plan: refuse (A). Defaulting the type to `plan` was
  rejected because a filer who never named `plan` would get a session spawned,
  and one flag would silently change the default type.
- Q2, who is refused: everyone (A). Agents-only would leave person-filed todos
  stranded with no planning route — the problem this task fixes.
- Q3, `task update`: refuse retyping to todo/bugfix without a plan (B). Clearing
  a plan stays allowed: it is deliberate and rare, while retyping back is the
  easy slip.
- Q4, spawning: Mike chose neither default — `--spawn` or `--no-spawn` must be
  given on every plan-task filing, and the guide tells agents to ask the user
  whether to spawn.
- Q5, minimum plan length: 128 characters (B). In the existing data every
  placeholder plan is at most 65 characters and every real concise plan at
  least 277; 256 left little headroom and 512 refused ten real plans.

Decided without asking (Mike could object): the gate lives in `cli.task_add`
so internal creators (session-resume container, epics) are unaffected; "has a
plan" is plan prose, not items; no data migration (unplanned todos/bugfixes
were already retyped by hand); `task update --type plan` keeps spawning
nothing; the type becomes `todo` since this changes behavior rather than
fixing a defect.
