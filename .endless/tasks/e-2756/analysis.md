## Decisions made in planning (Mike, in the planning chat)

- **The runner stays local; only commands run remotely** (Q1-A), like Ansible. The host needs the project's toolchain but no Endless install. Rejected:
  - running `endless-go verify` on the host — it depends on sandbox reset, the tmux fixture and worktree identity, and would need a Windows build;
  - a free-form test command — it gives no per-test results and no CTRF, and is not the task's suite.
- **Code reaches the host as `git archive <sha> | ssh tar -x` into a fresh directory per run** (Q2-A). It tests exactly the commit the report names and needs only `tar` remotely.
  - rsync/rclone sync the working tree, which brings uncommitted and ignored files such as an untracked `go.work`, and they add tools on one end or the other.
  - Unison, Mutagen and Syncthing solve two-way or continuous sync, which a test run does not need.
  - Hypervisor shared folders only work for a VM on the same machine.
  - Delta transfer is the one gain they offer, and it is deferred until a large repo makes it matter.
- **The host must provide a POSIX `sh`** (Q3-A; Mike asked whether this limits tests to WSL — it does not). On Windows this is Git for Windows' `sh.exe`, which only launches commands: `go.exe` runs natively, building and running Windows binaries against the real Windows APIs. WSL would be Linux and is not used. `MSYS_NO_PATHCONV=1` turns off MSYS's rewriting of path-like arguments. Sending scripts on stdin to `sh -s` keeps `cmd.exe`, Windows OpenSSH's default shell, out of the way.
- **A remote pass is recorded like a local one, with the host in the report filename** (Q4-A). A gate that requires named hosts to pass is deferred to E-2762.
- **The latest user run at the current commit decides status, local or remote** (Q6-c). A pass moves the task to `unlanded`; a failure moves an `unlanded` task back to `unverified`. A remote run then behaves like a local one, so the command is a flag on `verify` (Q5-A) rather than a new verb. The known cost: a Mac failure followed by a Windows pass reads as landable until E-2762 makes both required.

## Decided without asking (Mike could object)

- The host is named by its SSH destination and passed straight to the system `ssh`, so the user's SSH config supplies user, port and keys. There is no host registry; a setup command is E-2763.
- The system `ssh` binary with `BatchMode=yes` is used rather than a Go SSH library, so the user's agent and config apply and a run never waits on a prompt.
- The per-run directory under the host's login directory (the remote user's home directory):
  - lets concurrent runs never collide;
  - guarantees no file from an earlier commit lingers;
  - keeps the host's disk from filling.
- HOME/XDG isolation is skipped remotely: it protects the developer's own config (ED-1583), which does not live on a test host. The suite's `[env]` table still applies.
- The Endless-only steps (sandbox reset, tmux fixture, `as_agent` environment file) exist for Endless's own suites. Remote support for those suites is deferred to E-2764. The built-in `go.mod` tidiness rows don't depend on the platform, so the local run covers them.

## Follow-ups filed

- E-2762 — gate landing on hosts a suite requires. It also carries Mike's question about whether project config lists required hosts as well as `verify.toml`.
- E-2763 — a command that sets up an SSH destination.
- E-2764 — support Endless's own suites in remote verify.
