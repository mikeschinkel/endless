## Approach

`endless task verify --host <dest>` runs the task's own verification suite with the runner on the user's machine and every command executed on `<dest>` over SSH. The host needs `sshd`, a POSIX `sh`, `tar`, and the project's own toolchain; nothing from Endless is installed there.

### Command surface (Python, `src/endless/verify_cmd.py`, `src/endless/cli.py`)

- `task_verify` gains `--host <dest>`; `run_verify` passes it to `endless-go verify --host <dest>`.
- The own-task-only refusal and the dirty-tree refusal (`_require_clean_tree`) run exactly as for a local run, before anything reaches the host.
- On a pass, `_record_passing_run` records the CTRF report on main as for a local run, with the host in the filename: `verify-<UTC timestamp>-<short sha>-<host>.ctrf.json` (host sanitized to filename-safe characters). A local run's filename is unchanged.
- Status, local or remote alike — the latest user run at the task's current commit decides:
  - a pass moves the task to `unlanded` (`unlanded.record_pass`, unchanged);
  - a failure moves an `unlanded` task back to `unverified` (new `unlanded.record_fail`).
  - An agent's run moves nothing, as today.
- The transition table (`internal/taskstatus/transitions.go`) admits `unlanded → unverified` for a user's failing verify, and the lifecycle diagram is regenerated with `just lifecycle-index`.

### Runner (Go, `internal/verifycmd`, `internal/verify`)

- `verifycmd.Run` accepts `--host <dest>`.
- A command executor seam replaces the direct `exec.Command` in `execCapture` and in the setup/teardown/shell paths: drivers produce the shell command they already build (`goTestCmd`, the shell driver's `sh`, the generic driver's command) and hand it to an executor.
  - The local executor runs `sh -c <cmd>` as today.
  - The SSH executor runs the system `ssh -o BatchMode=yes <dest> sh -s` and sends the script on stdin: `export MSYS_NO_PATHCONV=1`, the suite's `[env]` table, `cd` into the run directory (plus the check's `dir`), then the command. No remote command line relies on the login shell's quoting, so Windows' default `cmd.exe` shell never interprets a script.
- A driver whose stream is a file (`StreamFile`, e.g. `pytest`) writes it inside the remote run directory; the executor fetches it back with a second `ssh … cat` before normalizing.
- Remote run sequence:
  1. Probe the host over `ssh … sh -s`: reachable, `sh` present, `tar` present. Each failure is a refusal naming the host and what is missing — never a test failure.
  2. Create the run directory `.endless-remote/<project>/e-NNNN-<timestamp>` under the host's login directory.
  3. Transfer the tested commit with `git archive --format=tar <sha>` piped into `ssh <dest> tar -xf - -C <run dir>`.
  4. Run setup → checks → teardown through the SSH executor. Normalizing, merging and CTRF writing stay local and unchanged.
  5. Remove the run directory unless `--keep` is given; with `--keep`, print its path.
- A remote run skips the Endless-only steps — `resetSandbox`, `writeEndlessTmuxConfig`, `writeAgentEnv`, HOME/XDG isolation — and the built-in `runGoModChecks` rows.
- `printSummary` heads a remote run's summary with the host; output and exit code otherwise match a local run.

### Tests

- Go tests drive the SSH executor against a stub `ssh` placed first on PATH that drops its options and runs the command locally. They cover transfer, a passing and a failing gotest check, a StreamFile check, the probe refusals and `--keep`.
- Python tests cover the host-bearing report filename, `record_fail` demoting an `unlanded` task on a user's failing run, and an agent's failing run leaving status alone.
