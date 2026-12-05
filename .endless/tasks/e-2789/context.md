Added 2026-12-05 by the E-2787 planning session, from Mike:

- **Beyond forks: a contractor on a team that doesn't use Endless.** A
  contractor at a big company may want to use Endless where the team won't or
  can't adopt it. That checkout is a clone of the team's own repository, not a
  GitHub fork, but it needs the same setup:
  - `main` follows the team's main
  - Endless's commits live on a branch that never goes to the team
  - the work goes out on a clean branch

  Registration therefore covers any checkout whose receiver does not use
  Endless, not only forks. E-2787 adds the project setting this keys off,
  `receiver_uses_endless` in `.endless/config.json`. Its `worktree push`
  refuses a task that needs a clean branch and names this task.

- **Pushing Endless's branch to a private repository.** Mike: "We need support
  for pushing to a private repo." When Endless's branch must not go to the
  team's (or upstream's) remote, it has no copy off the machine unless it can
  be pushed to a private remote of the user's own.

- **Relation to E-2488** (moving Endless's records off the default branch, a
  brainstorm for later). E-2488 already settled with Mike that "a separate
  repo for the records ... is a later configuration option on the same
  design: only the remote holding the branch differs". The branch for
  Endless's commits here and E-2488's records branch answer the same
  question. Mike wants this work done before E-2488, so the design here
  should leave E-2488 room to adopt it rather than replace it.
