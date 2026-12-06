**Why trace instead of fix (Mike, 2026-12-05).** The template commit that started this task is E-2684's P8 and P10, already underway in the same code. What E-2684 does not address is that nothing in the output pointed back to the spawn that made the commit. Endless still commits on task branches on purpose after E-2684 (worktree land's verbs bundle, register's worktree-rules commit), E-2797 owns ledger commits made while the main checkout is on another branch, and any future caller that bypasses the commit layer can repeat the bug.

**Trailer content (Mike, Q1).** Command and task only. A session trailer was rejected: a session ID means nothing on another machine and can mostly be derived from the task and the commit's date and time. Mike wanted the full command line, shortened for long and wrapping text and temp file names, rather than only the command name.

**Shortening (Mike, Q6, Q7).** The cut is 25 characters and shows the first 25 followed by `…`, so the text stays recognizable; the full text is already in the ledger. Paths outside the project become `<external>` because they describe one machine's layout and mean nothing on another. Project paths are relative to the project root rather than starting with `~`, because every shell and Endless's other output read `~` as the home directory, and a project-relative path is what git itself prints.

**Ledger commits (Mike, Q2 = A).** One trailer per distinct command on each amend, so the commit message alone lists every command that contributed, readable on any machine. Keeping only the latest would name one command for a commit holding others' events; leaving ledger commits bare would leave E-2797's case untraceable, since ledger lines record the task but not the command.

**`--command`, not an environment variable (Mike, Q4 = B).** A variable is inherited by every child process: `task spawn` starts a Claude Code session, and its later commits would be credited to `task spawn`. E-1063 also ports the Python CLI to Go, after which a Python-to-Go bridge has no purpose, while a flag still serves direct endless-go calls. `--command` matches the trailer it fills; `--origin`, `--source`, `--action`, `--called` and `--executed` were weighed.

**`task unsettled` (Mike, Q3 = C).** Separate groups plus a verdict line, because the homelab confusion came from a verdict that read like unfinished task work.

**No clearing feature (Mike, Q5).** Deliberate Endless commits on a task branch are meant to land with it, and stray ones are bugs whose content usually belongs elsewhere; the fix is the bug, which the trailer identifies. Removing secrets is history rewriting and applies to any commit.

**Why todo, not bugfix.** The re-scope turned the task from fixing a misrouted commit (now E-2684's) into new behaviour: recording and showing commit origins.
