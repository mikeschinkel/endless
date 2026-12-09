Today `internal/tmuxservers/conf.go` writes each server's conf to begin with `source-file -q` of the system tmux.conf and the user's first tmux.conf, then adds Endless's settings. A user whose tmux.conf loads tmux-resurrect and tmux-continuum with `@continuum-restore 'on'` therefore runs both plugins inside Endless's servers.

Observed during E-2817 (2026-12-07): after the 2026-10-16 reboot, endless-console started 8 seconds before endless-tasks, so continuum restored the user's last snapshot from the pre-Endless default tmux server into it. That brought back stale sessions (active, background, paused, pending, recovery, tealeaves). endless-console then kept saving them every 5 minutes, so every later snapshot carried them, and each reboot restored them again. The stale `pending` session kept bare shells cd'd into 9 task worktrees, which kept the worktree reaper from reclaiming them for seven weeks. All resurrect snapshots since then came from endless-console; endless-tasks was never saved. Which server receives the restore is decided by start order.

E-2298 asked the opposite (make continuum work despite Endless's extra server); this direction supersedes it. PRODUCT: affects every Endless user whose tmux.conf loads plugins.

## Endless's servers also stop continuum on the user's own server (2026-12-09)

Not sourcing the user's conf is not enough to meet "the user's own default tmux server, plugins included, behaves exactly as it does without Endless."

tmux-continuum counts every process of the user's whose command line starts with `tmux` (its helpers.sh, `ps -u <uid> -o "command pid" | grep "^tmux"`). If any process other than its own server is found, it installs no auto-save, and on a fresh start it skips auto-restore. Endless's servers and their clients appear in that list as `tmux -S <socket>`, so continuum on the user's own server stays inert while Endless is running.

The finding comes from E-2298, which was declined for proposing the opposite fix. It still applies under ED-1708. One possible fix is to start Endless's tmux processes under a name that does not begin with `tmux`, for example a symlink or argv[0] named `endless-tmux`. Planning should confirm that the name is the only thing continuum matches.
