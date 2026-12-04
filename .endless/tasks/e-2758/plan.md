# Plan — a restored task window starts where its Claude works

## The change

`restore` names the new window's start directory. Today it asks for the task's
project path; it should ask for the task's worktree, and fall back to the
project path when there is no worktree on disk.

That is the whole behavioural change. The window's name, its ordering, the
resume typed into it and the resume's own directory handling are untouched.

## Why the fallback, and not a refusal

A recorded window can name a task whose worktree was reaped after a land, and
a restore that refused such a window would lose the window rather than
mis-root it. The project root is a working directory where `endless` commands
resolve the project, so it remains the honest answer when there is no worktree.
A restore must never fail on a directory question.

## What this does not do

It does not change where the monitor and shell panes start. Those are
observation surfaces onto the main database, and the main checkout is right
for them for the reason spawn records.

It does not repair the windows already standing in a project root. Those are
live sessions; moving a running pane's directory under it is not something a
restore should do, and the next relaunch in a fixed window gets the right
directory on its own.

It does not decide which task types want a worktree at all. Task types that
work in the project root by nature are a separate question, already owned
elsewhere.

## How it is checked

The restore is already driven from a test against a real tmux server with
recorded windows. The assertion is the created window's start directory: the
task's worktree where one exists, the project path where none does.
