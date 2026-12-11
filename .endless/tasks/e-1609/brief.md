Decide how Endless should support projects that pin tool versions with mise (or asdf / .tool-versions), without making mise a requirement.

E-1596's plan forbids requiring any external tool for the core feature. Since this task was filed, Endless has moved toward resolving tools itself: go-binaries already finds a binary meeting a version constraint and treats mise and asdf install directories as candidate sources.

Options found in a first look (none decided):
1. Pass mise's real data and config directories through verify's HOME/XDG isolation. Shim-based mise users likely break today because verify swaps HOME for a temporary directory while keeping PATH. Unconfirmed; may be a separate small todo.
2. Read declared versions (mise.toml, .tool-versions, go.mod toolchain) and resolve matching binaries with go-binaries, putting them first on the run's PATH. Needs no mise.
3. Wrap checks in `mise exec` as a runner variant, as originally filed. Requires mise.

Questions to settle: which files declare versions, which tools Endless resolves, how this interacts with GOTOOLCHAIN and uv's Python pinning, how it layers with setup/env, and whether it reaches beyond verify (build, landing). PRODUCT framing matters: describe behaviour for someone else's project on another machine.
