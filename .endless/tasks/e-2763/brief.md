## Objective
Give Endless a setup subcommand that prepares an SSH destination for remote verify (endless task verify --host <dest>, from E-2756), so a user does not configure their ssh config, keys and the host's prerequisites by hand.

## What a session needs to start
A remote host needs sshd, a POSIX sh, tar, and the project's toolchain.

## Success criteria
- One Endless command takes a user from a reachable machine to a destination that endless task verify --host accepts, and reports what is missing on the host.