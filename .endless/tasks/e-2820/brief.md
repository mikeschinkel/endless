Fully decouple Endless's use of tmux from however tmux is configured on the user's machine. This covers both Endless tmux servers, endless-console and endless-tasks.

- **No user or system configuration.** Neither server sources the system tmux.conf or the user's tmux.conf, so neither loads any plugin the user configured. In particular, tmux-resurrect and tmux-continuum never run on endless-console or endless-tasks.
- **Adoption comes first.** The settings Endless needs from the user's configuration are adopted first into the tmux config Endless ships. That curation is owned by E-1850, which blocks this task. Without it, dropping the source-file would strip those settings from Endless's servers.
- **The user's own tmux is untouched.** The user's own default tmux server keeps tmux-resurrect, tmux-continuum and the rest of their configuration.
- **No writes to the user's files.** Neither server writes to or overwrites the user's tmux configuration or the user's resurrect save files.
- **Persistence lives in Endless.** endless-tasks already does this itself: hooks in its generated conf call `endless tmux record-windows` to record its task windows, and `endless tmux start` reopens them. endless-console gets the equivalent. Endless records what the console server holds and restores it when that server starts. Planning decides exactly what that is (sessions, windows, panes, cwd), using the endless-tasks mechanism as the model.

Success means all of the following:
- The generated conf for either server contains no `source-file` of a user or system file.
- After a reboot, neither server restores anything from a tmux-resurrect snapshot.
- Neither server's sessions appear in the user's resurrect saves.
- After a restart, endless-console comes back as Endless recorded it.
- endless-tasks restores exactly as it does today.
- The user's own default tmux server, plugins included, behaves exactly as it does without Endless.

This reverses the layering that ED-1607 chose, where Endless's config sources the user's tmux config first. Record the reversal as a decision when this task is planned.
