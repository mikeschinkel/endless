# E-1609 synthesis: how Endless supports mise-pinned tool versions

## Direction
Endless **accommodates** version managers; it does not **embrace** them. When a team uses mise (or asdf, or another), Endless delegates to that manager. When a team uses none, the team notices nothing. Endless does not parse version-manager files (mise.toml, .tool-versions) or track changes to a manager's layout. Someone who uses mise is assumed savvy enough to configure it. Endless's job is to state exactly what *it* needs and did, and to leave working out what mise needs to the user.

No decision was recorded. Mike prefers not to file "never" rules, and this outcome plus E-2827's brief carry the reasoning, which stays a reason rather than a rule.

## What happened to the brief's options
- **Option 1 (pass mise's directories through verify's HOME/XDG isolation):** viable, because it parses nothing and mise does its own resolving. But hard-coding mise's paths would make core track mise's layout. **Reshaped:** core gets a generic passthrough of host paths and env vars from an *injected source* (a Go interface or an option closure). Endless implements it from per-machine user config. verify.toml stays project-only, so it remains portable to the standalone runner (E-1793) and embedded use. The breakage itself is unconfirmed: probably only shim users break, while `mise activate` users have absolute install paths on PATH. Reproducing it is E-2827's first step. Per ED-1550, it was not filed as a separate todo.
- **Option 2 (Endless reads version declarations and resolves through go-binaries):** **retired.** It would mean owning mise's semantics (fuzzy versions, [env], layering, aliases) and disagreeing with mise when they drift.
- **Option 3 (`mise exec` as a runner variant):** **folded** into opt-in pluggable providers. A mise provider delegates to mise (`mise env --json` / `mise exec`). An asdf provider does the same through asdf. With no provider, nothing changes. This answers the concern that a team invested in mise would leave Endless if mise were only half supported.

## Precedence
Native ecosystem pins win (go.mod toolchain/GOTOOLCHAIN, uv's .python-version / requires-python), unless the team opts into a provider.

## Failure reporting (general principle Mike restated)
When something breaks, Endless tells the user or agent what broke and how to fix it, or at least where to look. For isolation failures that means naming the executable the command resolved to, that HOME/XDG were isolated and where, and which passthrough was in force. That needs no knowledge of mise.

## Promising addition
verify.toml may *declare* that a project expects a toolchain provider, without configuring it, so a fresh machine is told "this project expects mise; your machine config provides no passthrough."

## go-binaries
go-binaries (E-2633) treats mise and asdf install directories as built-in candidate sources. That is the same "know the manager's layout" habit inside a library, and EQ-399 (a mise XDG_DATA_HOME fallback added beyond plan) shows it growing. Mike agreed. A message went to E-2633's session suggesting two things: move the mise and asdf directories into the existing caller-given directories, supplied by the app or a provider; and have no-match errors list every directory searched. Mike decides there.

## Scope and timing
This is a "later" concern, not a blocker for E-1596. Mike addressed it so that E-1596 can close. The work relates to E-1596 and is not its child.

## Follow-ups
- **E-2827** (plan, later): Accommodate version managers like mise in verify. It covers the passthrough seam, failure diagnostics, the optional declared expectation, and pluggable providers, starting with reproducing the shim breakage. It relates to E-1596, E-1609 and E-1793.
- Message sent to E-2633's session (go-binaries) on the built-in mise/asdf sources and EQ-399.
