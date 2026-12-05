**Dependency.** go.mod requires `github.com/mikeschinkel/go-cfgstore v0.5.0` (published, and its own go-pkgs requirements are tagged releases). go.mod carries no `replace` directive, as it does on main since E-2523; local development against an unreleased go-cfgstore goes through the uncommitted go.work. `GOWORK=off go build ./...` and `GOWORK=off go test ./...` pass, so the build is proven against the tag rather than whatever go-cfgstore checkout is on disk.

**Merge (Mike, Q1 = B: port today's body).** `EndlessConfig.Merge` takes `cfgstore.MergeArgs[*EndlessConfig]` and never calls `args.Decode`. It reads the layer's file decoded alone with `args.Layer()` and reproduces v0.4.1's results:

- CLI layer: the accumulated value becomes the layer as decoded.
- Project layer whose file decodes to the zero value: no change (v0.4.1 treated such a file as absent).
- Project layer when nothing was loaded before it (a project-only load, `LoadProject`): the accumulated value becomes the layer as decoded.
- Project layer otherwise: the accumulated value becomes `mergeLayers(project, accumulated)`.

`mergeLayers(c, o *EndlessConfig) EndlessConfig` is today's `Merge` body moved verbatim, receiver = project layer, `o` = CLI layer, so every field rule (project wins when set; empty and "unset" inherit; per-key Checks; Tmux CLI-only; AutoSpawn.Enabled/Cap, Prime, MainSync.Enabled, FaultTriage.Enabled never inherited; per-attribute ProjectStatus colors; GitHooks layered) is decided by the same code as today.

**ApplyDefaults** returns nil: endless sets no load-time defaults; its layer-aware defaults stay in the lookup helpers.

**Validate / Normalize.** `validateOptIns(args.SourceFile)` moves from `Normalize` to `Validate`, which v0.5.0 runs once per file decoded alone with that file's path. `Normalize` becomes a no-op: v0.5.0 runs it after every layer on the accumulated value, where a refusal could name the wrong file.

**Tests.** internal/config/merge_test.go keeps its cases, calling `mergeLayers(project, cli)` where they called `project.Merge(cli)`. A new load test writes real CLI and project files under a temp root (a `cfgstore.DefaultDirsProvider` with `CLIConfigDirFunc` and `ProjectDirFunc` pointed there) and asserts the four adapter cases above through `Load` and `LoadProject`, plus a bad opt-in value refused with its own file named.
