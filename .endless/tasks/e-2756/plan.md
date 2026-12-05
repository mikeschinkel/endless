## Approach

One `endless task verify` runs the task's suite on every **target** it declares, in parallel, and the task's status follows the whole run.

- A target is a named place a suite runs. `local` is the user's own machine; any other name is a remote host reached over SSH.
- The committed config names targets. Each user maps a remote target name to their own SSH destination.
- The runner stays on the user's machine; a remote target only executes commands. A remote host needs `sshd`, `tar`, the project's own toolchain, and either a POSIX `sh` or Windows PowerShell. Nothing from Endless is installed there.

### Targets

- `targets = ["local", "windows"]` may appear in the project-level `.endless/verify.toml` (`verify.ProjectConfig`) as the default for every task. A per-task `verify.toml` may set `targets` to replace that list (`verify.Merge`).
- With neither file setting it, `targets` is `["local"]`, so every existing suite behaves as today.
- A machine-scoped setting maps each remote target name to an SSH destination (for example `windows` → `tester@wintest.home`). It lives in the user's machine settings file, never in the repo. E-2763's setup command will write it later; until then the user sets it with the settings command.
- A run refuses before anything executes when a declared target has no mapping, naming each one, unless `--bypass <target,…>` names it.
- `--bypass <target,…>` skips the named targets, mapped or not, so a user can iterate on a subset. The summary lists them as bypassed.

### Status (Python, `src/endless/verify_cmd.py`, `src/endless/unlanded.py`)

- A user's run that executes every declared target and passes on all of them moves the task to `unlanded` (`unlanded.record_pass`).
- A user's run in which any target fails moves an `unlanded` task back to `unverified` (new `unlanded.record_fail`).
- A run with any target bypassed never moves status, pass or fail, and says so.
- An agent's run moves nothing, as today.
- The transition table (`internal/taskstatus/transitions.go`) admits `unlanded → unverified` for a user's failing verify, and the lifecycle diagram is regenerated with `just lifecycle-index`.
- One CTRF report per target is recorded on main for a passing run: `verify-<UTC timestamp>-<short sha>-<target>.ctrf.json`. A run whose targets are only `local` keeps today's filename.
- The own-task-only refusal and the dirty-tree refusal (`_require_clean_tree`) run once, before any target starts.
- `task_verify` gains `--bypass`; `run_verify` passes it to `endless-go verify`.

### Host shells

A remote target speaks one of two shells:

- **posix:** each script goes to `sh -s` on stdin.
- **powershell:** each script goes as `powershell -NoProfile -NonInteractive -EncodedCommand <base64 UTF-16LE>`. The script arrives byte-for-byte whatever the host's SSH default shell is (`cmd.exe` on E-2755's VM), and it ends with `exit $LASTEXITCODE` so the native exit code comes back. A script that would exceed the Windows command-line limit is refused, naming the check.

The first connection to each remote target (the probe) does four things:

1. It detects the shell: powershell if `powershell` runs, otherwise posix if `sh` runs, otherwise the target is refused.
2. It checks that `tar` is present.
3. It reads the host's environment (`Get-ChildItem env:` or `env`) for `[env]` expansion.
4. It reports an unreachable host (`ssh` exit 255) as a refusal naming the target and destination, never as a test failure.

The local target is posix.

### Manifest (`internal/verify/manifest.go`, `internal/verify/project.go`)

The shell's name is the key everywhere, so a later shell (`cmd`, `bash`) is one more key in the same places.

- `[[check]]` gains `powershell`, a command with the same `equals`/`contains` assertions as `sh`. A check may carry `sh`, `powershell` or both. `runner` checks are unchanged: their drivers build the command for either shell.
- `setup` and `teardown`, in both the per-task and the project-level file, accept either the existing list of strings, which means `sh`, or a table keyed by shell name: `setup = { sh = [...], powershell = [...] }`. A custom unmarshaler decodes both forms, and the schema version stays 1.
- A target uses the forms for its shell. A legacy `verify.sh` suite counts as an `sh` form.
- A run refuses before anything executes when any declared, non-bypassed target's shell lacks a form for a check, or for setup or teardown steps the suite has, naming each target and missing form. The shells of remote targets are known only after the probe, so all probes run before any target starts.

### Runner (Go, `internal/verifycmd`, `internal/verify`)

- `verifycmd.Run` reads the effective targets, resolves the mappings, applies `--bypass`, probes every remote target, checks the forms, then runs the targets concurrently.
- Each target's output is collected and printed as one block, headed with the target name, as the target finishes. A combined summary closes the run, and the exit code is 0 only if every executed target passed.
- An executor seam replaces the direct `exec.Command` in `execCapture` and in the setup, teardown, shell and script paths. A driver asks the executor's shell for the command it builds (`goTestCmd` and the pytest and generic drivers each render for posix and powershell), and the executor runs it.
  - The local executor runs `sh -c <cmd>` as today.
  - The SSH executor runs the system `ssh -o BatchMode=yes <destination>` with the script for the host's shell. The script sets the suite's `[env]` table, changes into the run directory plus the check's `dir`, then runs the command.
- `[env]` values on a remote target are expanded with the same `os.Expand` rules as locally, against that host's environment read by the probe.
- A driver whose stream is a file (`pytest`) writes it inside the remote run directory, and the executor fetches it with `scp` before normalizing.
- Each remote target:
  1. creates the run directory `.endless-remote/<project>/e-NNNN-<timestamp>` under the host's login directory;
  2. receives the tested commit via `git archive --format=tar <sha>` piped into `ssh <destination> tar -xf - -C <run dir>`;
  3. runs setup → checks → teardown through the SSH executor;
  4. has its run directory removed unless `--keep` is given; with `--keep`, the path is printed.
  Normalizing, merging and CTRF writing stay local.
- Only the `local` target performs the Endless-only steps (`resetSandbox`, `writeEndlessTmuxConfig`, `writeAgentEnv`, HOME/XDG isolation) and the built-in `runGoModChecks` rows.

### Coordination

- E-2591 (expressions in TOML values, underway) gets a note that `verify.toml` values may now be used on a remote host whose paths differ from the local machine's.

### Tests

- Go unit tests cover:
  - each driver's command and each script rendered for both shells, including the base64 encoding and `[env]` expansion against a supplied host environment;
  - the `targets` key and its project-default/per-task-replace merge;
  - the `powershell` key, both forms of `setup`/`teardown`, and the missing-form refusal;
  - the unmapped-target refusal and `--bypass`.
- Go integration tests drive a run with `local` plus a remote posix target concurrently, against stub `ssh` and `scp` placed first on PATH that drop their options and act locally. They cover transfer, a passing and a failing gotest check, a file-stream check, the probe refusals, per-target output blocks and `--keep`.
- Python tests cover:
  - the per-target report filenames;
  - all-pass moving the task to `unlanded`;
  - a failing target demoting an `unlanded` task;
  - a bypassed run leaving status alone;
  - an agent's run leaving status alone.
- Verification by the user: a go-dt task with `targets = ["local", "windows"]` and `windows` mapped to E-2755's VM, run once with `endless task verify`.
