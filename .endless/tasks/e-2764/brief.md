## Objective
Make endless task verify --host run Endless's own task suites on a remote host, including on Windows, with the same results they give locally.

## What a session needs to start
The remote host has no Endless install under E-2756's design; these suites drive Endless itself, so the host needs one, plus the sandbox reset, tmux fixture and as_agent steps the local runner performs.

## Success criteria
- An Endless task's suite that passes locally passes when run with --host against a prepared host.