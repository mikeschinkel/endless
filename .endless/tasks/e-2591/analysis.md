## Mike's answers (2026-11-28)

- Q1, how a value is marked as an expression: both forms. A whole value is an inline table, `NAME = { expr = "..." }`; a plain string may interpolate `${{ ... }}` segments.
- Q2, what an expression can see: `env`, a small fixed set of read-only functions (starting with `fileExists` and `readFile`), and `sh(command)`.
- Q3, when expressions are evaluated: before setup, so setup, checks, teardown and the built-in go.mod rows all see the same values.
- Q4, non-string results: strings, numbers and bools are allowed, numbers and bools formatted as Go's strconv formats them; `nil` means the table does not set that variable.
- Q5, entries referring to entries: yes, by on-demand recursion. Reading `env.X` evaluates entry X on first use and caches it; reaching an entry still being evaluated is a cycle and refuses the run.
- Not verify.toml-specific (2026-11-28): expressions are for any TOML file Endless reads; E-2680 is discussing a release.toml, land.toml exists, and more may follow. The mechanism lives in its own package, internal/tomlexpr, with verify.toml's env as its first consumer. Mike may later extract it as github.com/mikeschinkel/go-tomlexpr; for now it stays part of Endless.
- `sh()` takes no options argument. The command string controls its own environment and directory with ordinary shell: `env -u VAR cmd`, `env -i PATH="$PATH" cmd`, `VAR=value cmd`, `cd dir && cmd`.

## How other projects embed expr-lang (surveyed 2026-11-28)

expr-lang documents no interpolation syntax and no config-file convention. Eight projects that use it were read:

- Whole values: six mark an expression by a dedicated key whose value is a bare expression string (Argo CD Notifications `when:`, Argo Rollouts `successCondition:`, CrowdSec `filter:`, KEDA `formula:`, Woodpecker `evaluate:`, Argo Workflows `valueFrom.expression:`). CrowdSec's sibling keys `value:` / `expression:` choose literal or expression for the same field, which is the shape of `{ expr = "..." }`.
- Interpolation: only three interpolate, each with a different delimiter: Kargo `${{ }}`, Argo Workflows `{{= }}`, OpenTelemetry stanza `EXPR( )`. Kargo's docs say it chose `${{ }}` to mimic GitHub Actions. `${{ }}` is kept here for the same reason.
- Escaping: none of the three defines an escape for a literal delimiter; Kargo offers an alternate delimiter pair instead. Endless defines `$${{` for a literal `${{`, because existing plain strings must keep their meaning.

Sources: akuity/kargo docs/docs/50-user-guide/60-reference-docs/40-expressions.md; open-telemetry/opentelemetry-collector-contrib pkg/stanza/docs/types/expression.md; argoproj/argo-workflows docs/variables.md; crowdsecurity/hub parsers and scenarios.

## Decided while planning (open to objection)

- An interpolated segment ends at the first `}}` outside an expr string literal. An expression that needs `}}` itself, such as a nested map literal, uses the inline-table form.
- `sh()` runs with the run's environment as prepared before the table, the same environment expressions read for names the table does not define. It cannot see table entries implicitly, because on-demand evaluation cannot know which ones a command needs; a command that needs one is built with string concatenation.
- `nil` means the table does not set the variable, so a value inherited from the run's environment stays.
- Paths given to `fileExists` and `readFile` that are relative resolve from the repo root, where `sh()` also runs.

## Mechanism for on-demand recursion

`env` is not handed to expr as a map. Before compiling, an `expr.Patch` visitor rewrites every member access on `env` (`env.X`, `env["X"]`, `env[name]`) into a call to an Endless lookup function. The lookup returns a table entry's value, evaluating it on first use and caching it, or the run's environment value for a name the table does not define. An in-progress set detects a cycle. `$VAR` in plain strings goes through the same lookup, so a string entry may refer to an expression entry and the reverse.
