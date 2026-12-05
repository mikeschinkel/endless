## Decisions made in planning (Mike, in the planning chat)

- **The runner stays local; only commands run remotely** (Q1-A), like Ansible. The host needs the project's toolchain but no Endless install. Rejected:
  - running `endless-go verify` on the host — it depends on sandbox reset, the tmux fixture and worktree identity, and would need a Windows build;
  - a free-form test command — it gives no per-test results and no CTRF, and is not the task's suite.
- **Code reaches the host as `git archive <sha> | ssh tar -x` into a fresh directory per run** (Q2-A). It tests exactly the commit the report names and needs only `tar` remotely.
  - rsync/rclone sync the working tree, which brings uncommitted and ignored files such as an untracked `go.work`, and they add tools on one end or the other.
  - Unison, Mutagen and Syncthing solve two-way or continuous sync, which a test run does not need.
  - Hypervisor shared folders only work for a VM on the same machine.
  - Delta transfer is the one gain they offer, and it is deferred until a large repo makes it matter.
- **A Windows host is driven through PowerShell `-EncodedCommand`** (Q3-b, reopened after E-2755 landed). E-2755 made the VM's SSH default shell `cmd.exe` and left Unix tools off PATH, because Git Bash puts GNU tools ahead of Windows ones and rewrites path-like arguments, which hides Windows-specific failures. The original Q3-A (`sh` on every host) therefore no longer holds. Rejected:
  - building commands for `cmd.exe` — its quoting is hard to get right, and `%NAME%` cannot be escaped on a command line;
  - calling Git's `sh.exe` by path — that runs tests in the MSYS environment E-2755 rejected.
  The base64 command arrives byte-for-byte. The cost is PowerShell startup per check, roughly 0.3–1 s.
- **Checks carry a form per shell, and a missing form is refused** (Q7-d). A `[[check]]` may carry `powershell` beside `sh`, and `setup`/`teardown` may be tables keyed by shell name (Mike chose keying by shell name over `ps_`-prefixed keys, so a later shell adds one key in the same places, not three new ones; the key is `powershell`, naming what runs, with `pwsh` left free for PowerShell 7). The plain-list form still means `sh`. A run refuses a suite with no form for its shell, so a pass means every check ran on that host. Rejected:
  - skipping `sh` checks, recorded as skipped — a Windows pass would not prove them on Windows;
  - refusing any suite with an `sh` check — a suite could then never run on Windows.
  The cost is writing an assertion twice where a check must run on both shells.
- **`[env]` values are expanded against the host's environment.** Mike rejected an earlier draft that refused variable references on Windows as punting. The probe reads the host's environment once, and the same `os.Expand` rules used locally apply to it.
- **One verify runs every declared target in parallel, and status follows the whole run** (Mike, replacing the earlier `--host` flag and Q4-A/Q5-A/Q6-c). A per-invocation host flag would make every verify a run per host, and "latest run decides" existed only to paper over that. A run that executes every declared target and passes on all of them moves the task to `unlanded`; any failing target moves an `unlanded` task back to `unverified`. This absorbs E-2762's required-host gate, so E-2762 is superseded by this task.
- **The committed config names targets; each user maps them to SSH destinations** (Q8-b). A destination such as `tester@wintest.home` is one person's machine, so a committed file naming it would break for every other contributor and for CI. The cost is that configuring a remote run touches two places.
- **The project-level `.endless/verify.toml` sets the default targets, and a per-task `verify.toml` may replace them** (Q9-c). No task forgets the project's targets, and a task that needs a different list says so. Rejected:
  - per-task only — every task must remember;
  - project only — a docs-only task still runs on Windows, and a Windows-only suite cannot leave out `local`.
- **An unmapped target refuses the run unless `--bypass` names it; a bypassed run never moves status** (Q10-b, with Mike's `--bypass` requirement). A contributor without a Windows host can still get results, but only a complete run can unlock the land. `--bypass` also serves as the subset flag while iterating, so there is no separate `--target`.

## Decided without asking (Mike could object)

- A target's mapping is an SSH destination passed straight to the system `ssh`, so the user's SSH config supplies user, port and keys. The mapping is a machine-scoped setting; a command that writes it is E-2763.
- Targets run concurrently. Each target's output is collected and printed as one block, because interleaved live output from several machines cannot be read.
- All probes run before any target starts, because the missing-form refusal needs every remote target's shell.
- A legacy `verify.sh` suite counts as an `sh` form, so the Q7-d rule covers it without a special case.
- The system `ssh` binary with `BatchMode=yes` is used rather than a Go SSH library, so the user's agent and config apply and a run never waits on a prompt.
- The per-run directory under the host's login directory (the remote user's home directory):
  - lets concurrent runs never collide;
  - guarantees no file from an earlier commit lingers;
  - keeps the host's disk from filling.
- The shell is detected, PowerShell first: Windows PowerShell exists on every Windows host, and a Windows host with Git Bash on PATH would otherwise be driven through MSYS.
- `pytest` result files come back with `scp`, which Windows OpenSSH supports, rather than a shell `cat`/`Get-Content`, whose output encoding would alter the bytes.
- The `local` target is posix, so a check with only a `powershell` form is refused on `local` by the same missing-form rule; a Windows-only suite leaves `local` out of its targets.
- HOME/XDG isolation is skipped remotely: it protects the developer's own config (ED-1583), which does not live on a test host. The suite's `[env]` table still applies.
- The Endless-only steps (sandbox reset, tmux fixture, `as_agent` environment file) exist for Endless's own suites. Remote support for those suites is deferred to E-2764. The built-in `go.mod` tidiness rows don't depend on the platform, so the `local` target covers them.

## Follow-ups filed

- E-2762 — gate landing on hosts a suite requires. Superseded by this task.
- E-2763 — a command that sets up an SSH destination.
- E-2764 — support Endless's own suites in remote verify.
