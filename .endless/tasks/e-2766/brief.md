## Objective
Work out what support Endless could build in for configuring a Windows VM to run a project's tests on, given that what a test VM needs differs by language (Go, Python, Node, and others).

## What a session needs to start
- In the homelab project, E-2755 sets up one Windows VM for Go test suites by hand-written homelab tooling: Windows Server 2025 Evaluation on Proxmox, OpenSSH Server, Go and git matched to the versions on the Mac, a non-admin account for test runs, cmd.exe as the SSH default shell. It is one user's homelab, not a product feature.
- E-2756 will let Endless run a task's tests on a remote host over SSH; E-2763 adds a command to set up an SSH destination for verify. This brainstorm is about preparing the Windows machine itself, per language.
- E-2451 researches ad-hoc ways to run code under Windows from macOS.