The restore asks for the task's project path when it names the new window's
start directory. The pane it creates is the one it then types the resume into,
so it is Claude's pane, and the rule spawn documents applies to it: it should
start in the task's worktree.

The project root stays the right answer only where there is no worktree on
disk — a task that was landed and reaped, or one that never had one — so it
becomes the fallback rather than the rule.

Nothing else about the restore changes. The typed resume still changes to the
project root first, because `session resume` must reach the main database
before it resolves the target, and it still changes into the worktree before
the exec. What changes is where the pane is left standing afterwards.
