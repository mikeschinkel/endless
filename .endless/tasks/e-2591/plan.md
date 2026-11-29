## Approach

Expressions are a general mechanism for any TOML file Endless reads, not a verify.toml feature. This task builds the mechanism as its own package and makes verify.toml's `env` table its first consumer. Other files (land.toml, a release.toml from E-2680, others) adopt it when they need it.

**The package: internal/tomlexpr.** It imports no other Endless internal package and knows nothing about verify, so it can later move to its own module (github.com/mikeschinkel/go-tomlexpr) unchanged. It provides:
- **A value type** that decodes (`UnmarshalTOML`) from a TOML string or an inline table with the single key `expr`, usable for any field; any other shape is an error naming the key. Decoding compiles every expression, both `{ expr = ... }` values and `${{ ... }}` segments, so a syntax error surfaces at load.
- **An env-table resolver.** The caller supplies the table, a base environment, a working directory, and an optional predicate for keys it reserves. Resolving an entry runs an expression entry's program, or interpolates a plain string's `${{ }}` segments (`$${{` yielding a literal `${{`) and expands `$VAR` outside them. Every `env.X`, `env[name]` and `$X` goes through one lookup: a table entry is resolved on first use and cached, and any other name reads the base environment. A name already in progress is a cycle, reported with the chain of entries. Results are formatted (string as is; int, float and bool with strconv; nil sets nothing; anything else is an error naming the key).
- **The functions.** `fileExists(path)` and `readFile(path)`, relative to the working directory. `sh(command)` runs `sh -c` in the working directory with the base environment and returns stdout without trailing newlines; a non-zero exit is an error carrying stderr.

The on-demand lookup works by an `expr.Patch` visitor that rewrites member access on `env` into a call to the lookup before compiling (see analysis).

**verify.toml (internal/verify, internal/verifycmd).** `Manifest.Env` and `ProjectConfig.Env` become maps of the package's value type; `Merge` keeps its per-key rule, the task winning, whichever form each side uses; `ValidateEnvKeys` stays verify's reserved-key predicate. In verifycmd, `applySuiteEnv` calls the resolver with the run's environment from `prepareEnv` as base and the repo root as working directory, before `runSetup`, and applies the results with `overrideEnv` as today. A resolver error refuses the run before setup.

**Dependency.** `github.com/expr-lang/expr` at its newest tag, required by version.

**Docs.** One "TOML expressions" section in docs/guide/reference.md documents the syntax and functions for any file that adopts them. `.endless/tasks/CLAUDE.md` (with its shipped template in internal/shipped and the new hash in versions.go) and the verify.toml reference in docs/guide/orchestration.md document verify's `env` and link to that section instead of restating it.

**Tests.** internal/tomlexpr: both forms and a refused shape, interpolation and escape, `$VAR` outside segments only, an entry referring to another in both directions, a cycle and its chain, each result type, nil keeping a base value, the reserved-key predicate, `fileExists`/`readFile`/`sh` including a failing `sh`. internal/verify: decoding both forms in both files, a compile error naming key and file, merge across forms. internal/verifycmd: setup and a check seeing a computed value, and a resolver error refusing the run before setup.
