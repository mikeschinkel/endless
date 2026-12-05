## Approach

`endless task verify --host <dest>` runs the task's own verification suite with the runner on the user's machine and every command executed on `<dest>` over SSH. The host needs `sshd`, `tar`, the project's own toolchain, and either a POSIX `sh` or Windows PowerShell. Nothing from Endless is installed there.

### Host shells

A remote run speaks one of two shells:

- **posix:** each script goes to `sh -s` on stdin.
- **powershell:** each script goes as `powershell -NoProfile -NonInteractive -EncodedCommand <base64 UTF-16LE>`. The script arrives byte-for-byte whatever the host's SSH default shell is (`cmd.exe` on E-2755's VM), and it ends with `exit $LASTEXITCODE` so the native exit code comes back. A script that would exceed the Windows command-line limit is refused, naming the check.

The first connection to the host (the probe) does four things:

1. It detects the shell: powershell if `powershell` runs, otherwise posix if `sh` runs, otherwise the run is refused.
2. It checks that `tar` is present.
3. It reads the host's environment (`Get-ChildItem env:` or `env`) for `[env]` expansion.
4. It reports an unreachable host (`ssh` exit 255) as a refusal naming the host, never as a test failure.

### Manifest (`internal/verify/manifest.go`)

The shell's name is the key everywhere, so a later shell (`cmd`, `bash`) is one more key in the same places.

- `[[check]]` gains `powershell`, a command with the same `equals`/`contains` assertions as `sh`. A check may carry `sh`, `powershell` or both. `runner` checks are unchanged: their drivers build the command for either shell.
- `setup` and `teardown` accept either the existing list of strings, which means `sh`, or a table keyed by shell name: `setup = { sh = [...], powershell = [...] }`. A custom unmarshaler decodes both forms, and the schema version stays 1.
- A run uses the forms for its shell. The local run is posix today, so it uses `sh`.
- A run whose shell lacks a form is refused before anything runs, naming every form that is missing:
  - a check with only the other shell's form;
  - setup or teardown steps that exist only in the other shell's form.

### Command surface (Python, `src/endless/verify_cmd.py`, `src/endless/cli.py`)

- `task_verify` gains `--host <dest>`; `run_verify` passes it to `endless-go verify --host <dest>`.
- The own-task-only refusal and the dirty-tree refusal (`_require_clean_tree`) run exactly as for a local run, before anything reaches the host.
- On a pass, `_record_passing_run` records the CTRF report on main with the host in the filename: `verify-<UTC timestamp>-<short sha>-<host>.ctrf.json` (host sanitized to filename-safe characters). A local run's filename is unchanged.
- Status, local or remote alike — the latest user run at the task's current commit decides:
  - a pass moves the task to `unlanded` (`unlanded.record_pass`, unchanged);
  - a failure moves an `unlanded` task back to `unverified` (new `unlanded.record_fail`).
  - An agent's run moves nothing, as today.
- The transition table (`internal/taskstatus/transitions.go`) admits `unlanded → unverified` for a user's failing verify, and the lifecycle diagram is regenerated with `just lifecycle-index`.

### Runner (Go, `internal/verifycmd`, `internal/verify`)

- `verifycmd.Run` accepts `--host <dest>`.
- An executor seam replaces the direct `exec.Command` in `execCapture` and in the setup, teardown and shell paths. A driver asks the executor's shell for the command it builds (`goTestCmd` and the pytest and generic drivers each render for posix and powershell), and the executor runs it.
  - The local executor runs `sh -c <cmd>` as today.
  - The SSH executor runs the system `ssh -o BatchMode=yes <dest>` with the script for the host's shell. The script sets the suite's `[env]` table, changes into the run directory plus the check's `dir`, then runs the command.
- `[env]` values in a remote run are expanded with the same `os.Expand` rules as a local run, against the host's environment read by the probe, not the Mac's.
- A driver whose stream is a file (`pytest`) writes it inside the remote run directory, and the executor fetches it with `scp` before normalizing.
- Remote run sequence:
  1. Run the probe.
  2. Create the run directory `.endless-remote/<project>/e-NNNN-<timestamp>` under the host's login directory.
  3. Transfer the tested commit with `git archive --format=tar <sha>` piped into `ssh <dest> tar -xf - -C <run dir>`. That command line has no characters any SSH default shell treats specially.
  4. Run setup → checks → teardown through the SSH executor. Normalizing, merging and CTRF writing stay local and unchanged.
  5. Remove the run directory unless `--keep` is given; with `--keep`, print its path.
- A remote run skips the Endless-only steps — `resetSandbox`, `writeEndlessTmuxConfig`, `writeAgentEnv`, HOME/XDG isolation — and the built-in `runGoModChecks` rows.
- `printSummary` heads a remote run's summary with the host; output and exit code otherwise match a local run.

### Coordination

- E-2591 (expressions in TOML values, underway) gets a note that `verify.toml` values may now be used on a remote host whose paths differ from the Mac's.

### Tests

- Go unit tests cover:
  - each driver's command and each script rendered for both shells, including the base64 encoding and `[env]` expansion against a supplied host environment;
  - the manifest's `powershell` key and both forms of `setup`/`teardown`, with their validation and the missing-form refusal.
- Go integration tests drive the SSH executor end to end (posix) against a stub `ssh` and `scp` placed first on PATH, which drop their options and act locally. They cover transfer, a passing and a failing gotest check, a file-stream check, the probe refusals and `--keep`.
- Python tests cover the host-bearing report filename, `record_fail` demoting an `unlanded` task on a user's failing run, and an agent's failing run leaving status alone.
- Verification by the user: `endless task verify --host tester@wintest.home` against go-dt on E-2755's VM.
