**Two trailers on every Endless commit.** Every commit Endless makes by itself ends its message with Git trailers (`Key: value` lines in the message's last paragraph):

```
Endless: materialize handoff template handoff/plan.md

Endless-Command: endless task spawn --no-refocus E-2350
Endless-Task: E-2350
```

`Endless-Command` is the command line that caused the commit, shortened by the rules below. `Endless-Task` is the task the command was for, and is left out when the command was for no task (a lesson, a matcher). Subject lines do not change. This builds on E-2684's commit layer, which is why the task is blocked by it.

**Where the trailers are written.** The Go commit layer (internal/events, as E-2684 leaves it) takes an origin, the command line and optional task, on every entry point, and writes both trailers itself. One Go function builds the trailer text, including the shortening, so the rules exist once. Commit sites outside that layer (find them by searching src/endless and internal for `git commit` invocations; today they include worktree land's verbs bundle and auto-record commits, and register's commits) get the same trailer text from that function. Python reaches it through an endless-go command, and the trailers are passed as a second `-m` paragraph.

**How Go learns the command.** endless-go commands that commit take `--command <command line>`: the command line this commit is made for, given as one shell-quoted string. The Python CLI passes its own invocation (`endless` plus its arguments, shell-quoted). With no `--command`, endless-go records its own invocation, which covers a person or agent calling endless-go directly and Claude Code hooks. Go code committing in-process passes the origin as a parameter. No environment variable carries it.

**Ledger commits.** A ledger commit is amended while it stays unpublished, so on each amend the layer adds that command's `Endless-Command` and `Endless-Task` trailers unless a trailer with that exact value is already there (`git interpret-trailers --if-exists addIfDifferent`).

**Shortening `Endless-Command`.** Applied per argument, in this order:
1. A path under the system temp directory, a Claude Code scratchpad, or the project's `.endless/tmp/` becomes `<tmp file>`.
2. A path inside the project is written relative to the project root; inside a task worktree that keeps its `.endless/worktrees/e-NNNN/` segment.
3. Any other path becomes `<external>`.
4. Any other value containing a newline or longer than 25 characters becomes its first 25 characters, newlines turned into spaces, followed by `…`.

Flag names are never shortened; for `--flag=value` the rules apply to the value. An argument is a path when it is absolute, starts with a tilde, `./` or `../`, or names a file or directory that exists relative to the working directory. Paths are not subject to rule 4.

**`task unsettled`.** The unlanded-commit probe (internal/monitor's worktree-unsettled and landedness code, and the unlanded cache) reads each commit's `Endless-Command` and `Endless-Task` trailers along with its subject. A commit with an `Endless-Command` trailer counts as Endless-made. `task unsettled <id>` lists the session's own unlanded commits and Endless-made ones in separate groups, each Endless-made commit with its command and task. When every unlanded commit is Endless-made, the verdict says so in its first line. `--json` and `--agent` output carry the same split.

**Tests.** Go tests for the shortening rules, for the trailers on a replace and an append commit, for addIfDifferent on a ledger amend, and for the unsettled split and verdict. A Python test that a Python command's commit carries its own command line, and that endless-go called directly records its own.
