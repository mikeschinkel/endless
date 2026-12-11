Plan how verify accommodates version managers like mise and asdf, for teams that use one, without Endless taking on any manager's semantics, and without teams that use none noticing anything.

Shape settled in the E-1609 brainstorm (read its outcome first):

1. **Host passthrough seam.** The verify engine, whether embedded in Endless or the standalone binary, gets host paths and environment variables to carry through its HOME/XDG isolation from an injected source: a Go interface or an option closure. Endless implements it from per-machine user config. verify.toml stays project-only and portable, and core holds no knowledge of any manager's layout.
2. **Failure diagnostics.** When a check fails, the report says exactly what *Endless* needs and did: the executable the command resolved to, that HOME/XDG were isolated and where, and which passthrough was in force. It leaves working out what the manager needs to the user.
3. **Declared expectation (optional).** verify.toml may say that a project expects a toolchain provider, such as mise, without configuring it, so a fresh machine gets "this project expects mise; your machine config provides no passthrough."
4. **Pluggable toolchain providers** (mise, asdf, none). A provider supplies the passthrough and a run's PATH and env by delegating to the manager itself (for example `mise env --json` or `mise exec`), never by parsing its files. Native ecosystem pins (go.mod toolchain/GOTOOLCHAIN, uv's .python-version) take priority unless the team opts into a provider. No provider configured means nothing happens.

First step: reproduce the suspected breakage, where mise shim users fail under verify's HOME swap while `mise activate` users (absolute install paths on PATH) work. Size the passthrough from what actually breaks.

Success: a mise team's verify run behaves as it does in their shell once the team has configured a passthrough or provider; a team with no manager sees no change; and every failure caused by isolation names what Endless did and where to look.
