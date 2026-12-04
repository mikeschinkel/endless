## Objective
Let Endless run a task's tests on a remote host over SSH and bring the results back, starting with a Windows VM on the homelab.

## What a session needs to start
- Some projects (first go-dt) must prove their tests pass on Windows, and Mike works on a Mac. A homelab task sets up a Windows VM reachable over SSH.
- The remote run has to see the task worktree's branch as it is, so the work reaches the host somehow (push, sync or similar); how is for this task's planning.
- Endless already records verification runs (the verify ctrf files under .endless); a remote run's results could feed the same place.

## Success criteria
- From a task's worktree, one Endless command runs that task's test command on a named remote host and reports pass or fail with the output.
