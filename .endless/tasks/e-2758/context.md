After a crash, `tmux start` recreates each recorded task window and resumes
Claude in it. The resume moves its own process into the task's worktree before
it execs, so the restored Claude itself is correctly rooted — every session the
restore brought back was found in its own worktree. But the window is created
with the project root as its start directory, so the shell behind Claude stays
there for the window's whole life.

Quitting Claude in such a window drops to a prompt in the project root. A
session relaunched from that prompt runs with the wrong working directory:
inside a self-dev project every `endless` command is refused for want of an
explicit database, and an agent's file tools are blocked until the user moves
the working directory by hand. Several task windows were found in that state,
each dated on its own day rather than in a restore batch — the signature of a
later relaunch, not of the restore.

Spawn already writes the rule down: the side panes take the project's main
checkout, because they are observation surfaces onto the main database, and
Claude's own pane keeps the worktree, because that pane IS the branch's work.
`session goto --resume` follows it, creating its window on the worktree. Only
the restored window does not.
