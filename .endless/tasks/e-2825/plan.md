## Approach

### 1. Raise the open-file limit of every Endless tmux server
`tmuxservers.Server.StartSession` calls a new helper, `raiseFileLimitForChildren`, before it runs `new-session`. The helper reads `RLIMIT_NOFILE` and sets it again with `syscall.Setrlimit`, using the value it read: the soft limit Go raised to at start-up (the hard limit, capped at `kern.maxfilesperproc` on macOS). Calling `Setrlimit` explicitly stops Go from restoring the original soft limit in the processes it launches, so the tmux server forked by `new-session` inherits the raised limit, and so does every pane's shell and Claude. The console server, the tasks server and `projectstatuscmd`'s console start all go through `StartSession`, so the helper covers all three. A failure to read or set the limit is a warning, not a refusal; the server still starts.

### 2. Suppress the record hooks while restore runs
`tmuxservers.confBody` wraps each `RecordHooks` entry in a tmux format guard:
`set-hook -g <hook> "if-shell -F '#{@endless_restoring}' '' 'run-shell -b <record>'"`.
tmux evaluates the guard itself, so a suppressed hook launches no process. `tmuxstartcmd.restore` sets the server option `@endless_restoring` before it creates the first window and unsets it when it returns, on every path. `tmuxstartcmd.Run` unsets it unconditionally before it does anything else on the tasks server, so a start that died mid-restore cannot leave recording off. The existing direct `Record()` call at the end of `Run` writes the record once.

### 3. Warn about a reused server whose limit is low
When `startConsole` or `startTasks` reuses a running server, start asks the server for its limit with `run-shell 'ulimit -n'`. The command runs as the server's child, so it inherits the server's limit. If the limit is below the one `raiseFileLimitForChildren` would set, start prints a NO-REPORT warning. The warning names the server, its limit and the fix: `endless tmux stop <role>` then `endless tmux start`. If `run-shell` itself fails, the warning says the server could not start a command, which is the descriptor-exhaustion symptom, and gives the same fix.

### 4. Start each restored window with its resume as the window's command
`tmuxstartcmd.restore` resolves each recorded task before it creates its window. That means calling `resumewindowscmd`'s decision (`resolveTarget` and `decide`, refactored so `decide` does not need panes for a window that does not exist yet). A dispatched task's window is created by `new-window` with the resume line as its command, wrapped by the helper in step 5. Nothing is typed into a pane, so a shell that discards typeahead during start-up cannot lose the line. A task restore skips still gets its window, with a plain shell, and its line in the summary names the reason. `resumewindowscmd.Restore` keeps reporting the same per-window summary. The `resume-windows` sweep over windows that already exist (the post-crash path) still types into the kept pane: those shells started long before.

### 5. A pane Endless launches a program into drops to a shell when it exits
A new helper in `tmuxservers`, `ShellAfter(argv)`, returns `["$SHELL", "-ic", "<ShellJoin(argv)>; exec \"$SHELL\" -l"]`, with `$SHELL` read from the environment at launch and plain `sh` as the fallback. `-i` loads the user's shell configuration, so PATH matches a typed command. Every program pane Endless creates uses it:
- the restored window's resume (step 4);
- `spawnlaunchcmd`'s spawned window, whose pane runs Claude (`newWindowArgs` caller in `spawn_window.go`);
- the session monitor pane in `buildLayoutAround`, and `sessionmonitorcmd`'s `respawnArgs` for `session monitor --restart`, both through `MonitorCommand`'s caller rather than by changing `MonitorCommand`'s argv;
- the console's project-monitor pane in `projectstatuscmd.splitMonitorArgs`.

Session liveness maps a pane to its session by the pane id the session records at start, so a shell parent does not change it. Code that reads `pane_current_command` to tell a shell from a program keeps working, because after the program exits the pane's current command is the shell.

### 6. Skip an epic's window
`resumewindowscmd.decide` skips a task whose type is `epic`, with the reason "epic: no session of its own". `resolveTarget` carries the task type in `facts`. Both restore and the sweep apply it.

### 7. Handle each state of a server's socket at start
Before starting a server, `tmux start` classifies its socket path:
- **Socket present and the server answers:** reuse, as today.
- **Socket present, the server does not answer:** refuse. The refusal names the PID of each tmux process started with `-S <socket>`, found by matching process arguments (Endless always starts its servers with that argument, and a server keeps its starting argv), and gives the `kill <pid>` command. Start never deletes the socket and never kills anything.
- **Socket present with no process behind it:** left to tmux, which removes a refused socket itself. A test confirms this.
- **Socket absent, but a tmux process started with `-S <socket>` is running (an orphan):** start the new server, then print a NO-REPORT warning that names the orphan's PID, says its windows can no longer be reached, and gives `kill <pid>`.

The process lookup is one function in `tmuxservers` (`ServerPIDs(socket)`), using `ps -axo pid=,command=`.

### 8. Research and brainstorm resume without a base
In `session_cmd._resolve_recovery_base`, when no base is given, the task never landed and its branch is gone, a task of type `research` or `brainstorm` takes the project's base branch, resolved the way `task claim` resolves it, instead of refusing. Its deliverable is an outcome, so no particular commit is needed. `todo` and `bugfix` keep the refusal; E-2370 owns their classification and its wording.

### 9. Follow-ups on other tasks (no code)
- Add to E-2370's context the sequence that showed its refusal naming `<sha-or-branch>` without a concrete value (the E-2370 resume attempts in this task's planning), as evidence for its P1 wording.
- Add to E-2285's context a doctor check: an Endless tmux server whose open-file limit is below what Endless sets, with `--fix` running stop and start for that server.

## Tests
- `internal/tmuxservers`: a test that lowers the soft limit to 256, starts a throwaway server through `StartSession` on a temporary socket, and asserts `run-shell 'ulimit -n'` reports the raised limit.
- `internal/tmuxservers`: a test that a throwaway server with the raised limit holds more than 1024 descriptors (enough panes running `sleep`) and still answers `display-message` and `run-shell`.
- `confBody` golden test: each record hook carries the `@endless_restoring` guard.
- `ShellAfter`: argv shape, quoting of arguments with spaces and quotes, the `sh` fallback.
- A tmux test: a pane started through `ShellAfter` running `true` is left at a shell.
- `decide`: epic skipped with its reason; restore's decision for a not-yet-created window.
- `tmuxstartcmd`: restore creates a dispatched window with the wrapped resume as its command and creates a skipped one with a plain shell; `@endless_restoring` is unset after restore and at the start of `Run`.
- Socket classification: present-and-answering, present-not-answering (PID named, socket kept), stale socket (tmux replaces it), orphan (warning names the PID). Uses throwaway sockets only.
- Python `tests/test_session_resume_recover.py`: research and brainstorm with no branch and no landing resume at the project base branch; `bugfix` still refuses.

## Verification on a real machine
After install, `endless tmux stop tasks` then `endless start` with a large record: every recorded window's session starts, `endless errors list` shows no new hook errors from the restore, and the status line and window-click commands keep working. If hook errors appear, a launch stagger is added before the task is marked done.
