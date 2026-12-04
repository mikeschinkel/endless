# Plan — the guard's exemption reads the file it is about

## The change

`_endless_guard_runner_config` decides whether a config directory is the one
the verify runner wrote. It tests two things: that the directory holds nothing
but the runner's config file, and that the file's content is the private tmux
socket directory the runner writes.

The second test is the proof. The first is an extra condition the guard's
purpose does not need, and it is the one a sibling check breaks by writing a
log directory into the same isolated HOME.

The first test goes. The second stays exactly as strict as it is.

## Why this does not weaken the guard

The guard refuses a direct run so that a suite cannot read or write the user's
real config, real database or real tmux servers. What makes the runner's
config directory safe is not that it is empty of everything else — it is that
the config in it points at the run's own throwaway socket directory, under a
path the runner creates per run and removes afterwards. A config directory
somebody else wrote does not have that content, and still refuses.

So the listing test was never load-bearing. Removing it widens the exemption
only across files the runner's own isolation created.

## The guard belongs to no task

`_guard.sh` is shared by every suite, which is why the fix belongs in a task
of its own rather than in whichever suite happens to hit it. A suite that
worked around the ordering keeps working: ordering a shell check first is
still allowed, just no longer required.

## How it is checked

The guard is a shell function, driven directly: build a directory holding the
runner's config file and a sibling log directory, and assert the exemption
holds; then assert it still fails for a config file the runner would not have
written, and for a directory with no config file at all.

End to end, a manifest whose harness-sourcing shell check runs after a test
check passes rather than being refused.
