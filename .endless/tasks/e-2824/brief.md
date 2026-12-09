Adopt the tmux settings Endless depends on into a PRODUCT tmux configuration that Endless owns and ships. Today those settings exist only in Mike's personal tmux.conf and the conf.d fragments it sources. Endless's tmux servers then load that configuration instead of the user's.

- **What to adopt.** Inventory Mike's tmux configuration, with Mike, and split it into three parts:
  - settings Endless's integration needs or should provide to every user, such as key bindings, status lines, menus, mouse, terminal and escape-time settings, and options the Endless hooks rely on. These are adopted.
  - personal preferences. These stay in Mike's own config.
  - tmux-resurrect and tmux-continuum. These are excluded: Endless implements its own save and restore, so its servers depend on no plugins.
- **Where it lives.** Endless installs the configuration through `endless setup` (E-2086), as the version-controlled Endless tmux config the servers load (ED-1607). It ships with the repo rather than being generated from one machine.
- **Shaped for other multiplexers.** Name each adopted setting by what it does for Endless, not by its tmux syntax, wherever practical. A later multiplexer driver (E-1809), such as Herdr, can then provide the same behavior.
- **Out of scope.**
  - the user's own default tmux server, which keeps tmux-resurrect and tmux-continuum.
  - removing the source-file of the user's conf from Endless's generated confs, and the native save and restore. E-2820 does both.

Success means:
- On a machine with an empty user tmux.conf, both Endless servers behave as they do for Mike today, apart from resurrect and continuum.
- Nothing adopted refers to a path or tool specific to this machine.
