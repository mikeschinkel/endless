## Why this approach

ED-1528 refuses `--db` (both values) in a project that is not self-dev, so the instructions — not the refusal — are what is wrong outside Endless. Mike chose to make the text conditional (Q1-A) over revising ED-1528 to accept `--db main` as a no-op (which would hide that the flag selects nothing) and over defaulting the named commands to main inside a worktree (which would undo the explicit-`--db` rule in self-dev worktrees).

The renderer injects `self_dev` and `db_main` itself so the rule lives in one place; three different code paths build handoff vars, and any one that forgot the var would render the wrong text.

Copies of templates written into non-self-dev projects take precedence over the embedded template, so fixing the embedded text alone would leave every existing project broken. Mike chose upgrading untouched copies by hash of shipped versions (Q2-b) over leaving them, dropping the copy-as-override behavior (which loses edits to `.tmpl` copies without warning), a one-off string rewrite of user-owned files, or splitting the problem into its own task. The hash list also carries every future template fix to other projects.

For the shell helpers Mike chose Q3-a: the session subcommands the wrapper calls only ever use the main database, so they pin it themselves, and the snippet in each user's shell config carries no database logic that could go stale or cost a subprocess per call. `eeh` is not pinned because `errors list` deliberately requires an explicit `--db` inside a self-dev worktree.

`ets` and `eds` (Q4-a) are plain helpers. The self-dev worktree gate depends on the shell's current directory, not on who runs the command; Mike works from the project directory, where neither helper needs a flag.

The helpers fold into this task under ED-1550 rule (2): this task is open, not landed, and already changes the same shell-init snippet.
