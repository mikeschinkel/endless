## Approach

**Schema (internal/verify).** `Manifest.Env` and `ProjectConfig.Env` change from `map[string]string` to a map of an `EnvValue` type that decodes from either a TOML string or an inline table with the single key `expr` (`UnmarshalTOML`). Any other shape refuses the suite, naming the key and the file. `Merge` keeps its per-key rule, the task's value winning, whichever form each side uses. `ValidateEnvKeys` is unchanged and covers both forms. Loading compiles every expression, both `{ expr = ... }` values and `${{ ... }}` segments, with the patched `env` and the declared functions, so a syntax error refuses the suite at load.

**Evaluation (internal/verifycmd).** `applySuiteEnv` becomes the resolver. It holds the run's environment as `prepareEnv` built it, the table, a cache and an in-progress set. Resolving an entry:
- an expression entry runs its compiled program;
- a plain string has its `${{ }}` segments evaluated and interpolated, `$${{` yielding a literal `${{`, and `$VAR` expanded outside the segments.

Every `env.X` and `$X` goes through one lookup: a table entry is resolved on first use and cached, and any other name reads the run's environment. A name already in progress is a cycle, and the run is refused with the chain of entries. Results are formatted (string as is; int, float and bool with strconv; nil sets nothing; anything else refuses). Every entry is resolved before `runSetup`, and the results are applied with `overrideEnv` as today.

**Functions.** `fileExists(path)` and `readFile(path)`, relative to the repo root. `sh(command)` runs `sh -c` at the repo root with the run's environment from before the table, returns stdout with trailing newlines removed, and refuses the run on a non-zero exit, showing stderr.

**Dependency.** `github.com/expr-lang/expr` at its newest tag, required by version.

**Docs.** `.endless/tasks/CLAUDE.md` (and its shipped template in internal/shipped, with the new hash in versions.go) and the verify.toml reference in docs/guide/orchestration.md document both forms, `env`, the functions, `sh()`'s environment and directory forms, the `$${{` escape, `nil`, and the cycle rule.

**Tests.** internal/verify: decoding both forms in both files, refusing another shape, refusing a compile error naming key and file, merge across forms. internal/verifycmd: interpolation and escape, `$VAR` outside a segment only, an entry referring to another in both directions, a cycle refused with its chain, each result type, nil keeping an inherited value, `fileExists`/`readFile`/`sh` including a failing `sh`, and setup seeing a computed value.
