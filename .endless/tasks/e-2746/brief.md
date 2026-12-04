## Objective

Give agents a way to tell that a repo is ignored by Endless, and have them skip ignored repos when judging what a change breaks.

## What a session needs to start

- Mike, 2026-12-04: he does not want agents warning that a change breaks code in a repo that no longer matters.
- While planning go-dt's E-2740, an agent found a caller in go-cli/go-nextver, a retired proof of concept, by running `grep` across the directory that holds all of Mike's repos, and counted breaking it as a cost. Nothing told it the repo did not matter.
- go-nextver is now marked with `endless project ignore --marker`, which records it as ignored and writes an `.endless-ignore` file, but no guide, hook or command tells an agent to consult either before reporting breakage.
- `project forget` (E-2349) tombstones a mistaken registration and records no ignored row, so it does not serve this purpose.

## Success criteria

- An agent judging the impact of a change can learn, from something Endless provides, which repos under a path are ignored, and Endless's guidance tells it to leave those out.
