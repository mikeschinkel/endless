Using Endless productively today depends on Mike's local tmux configuration: the standard layout runs Claude Code in the left pane, 'endless session monitor' in the top-right pane, and leaves the bottom-right pane for ad-hoc endless commands.

A fresh clone of the repo does not get that config, so a new user has no working multi-pane setup and 'session monitor' has nowhere to live.

From the E-2223 brainstorm (decision ED-1607), this task now also owns:
- Endless runs its own tmux server (`tmux -L endless`), started by `endless start` (alias `endless tmux start`), with `~/.config/endless/tmux.conf` as its config.
- That config first sources the user's tmux config (`source-file -q ~/.tmux.conf`), then adds Endless's layer, including the window-visibility hooks the monitor gating task needs. Hooks defined in the file come back on every server start.
- Curating Mike's current tmux.conf with him: what belongs in Endless's layer, and what stays personal.
- The config source is version-controlled in the repo, and `endless setup` installs it.
- Today, launching Endless is piecemeal and works only on Mike's machine. This is the path for a PRODUCT user to start Endless after cloning.

## Update from Mike, 2026-12-09 (E-2817 session)

The direction has changed from ED-1607's layering. Endless's tmux servers no longer source the user's tmux config at all. E-2820 owns removing that source-file.

That makes the curation above a requirement:
- **Adopt into the shipped config:** the settings Endless's integration needs, and those it should give every user.
- **Keep personal:** everything else stays in Mike's own config.
- **Exclude:** tmux-resurrect and tmux-continuum. Endless implements its own save and restore (E-2820), so its servers depend on no plugins. Mike's own default tmux server keeps both plugins for non-Endless use.
- **Multiplexer-neutral names:** name each adopted setting by what it does for Endless, not by its tmux syntax, wherever practical, so a later multiplexer driver (E-1809), such as Herdr, can provide the same behavior.

**Success:** on a machine with an empty user tmux.conf, both Endless servers behave as they do for Mike today, apart from resurrect and continuum. Nothing adopted refers to a path or tool specific to this machine.
