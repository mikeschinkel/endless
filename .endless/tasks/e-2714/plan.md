## Approach

Today `gomodcheck.RerootModfile` rewrites every relative replace path (`./x`, `../x`) to the absolute path it resolves to from the module's counterpart directory in the main checkout. Keep that first resolution step, then sort each path by where it lands:

- **In-repo:** the path resolved from the main-checkout module directory lands at or under the main checkout root. Rewrite it to the worktree root joined with the same path relative to the main root. Example: from `teatext/examples` in go-tealeaves, `../` → `<worktree>/teatext`, and `../../teacolor` → `<worktree>/teacolor`.
- **Out-of-repo:** it lands outside the main checkout root. Keep it as the main-checkout absolute path, as today (for example, endless's `../go-cliutil`-style sibling replaces).

The in-repo branch has no fallback. If the target directory is missing from the worktree, `go mod tidy` reports "replacement directory does not exist" and the row fails, because main would fail the same way after the land. A replace that points at a directory in main's working tree that the repository does not hold is not accommodated.

When the main checkout and the worktree root are the same directory (verify run in the main checkout, or outside git), the in-repo mapping is the identity, so behavior there is unchanged.

### Code

- `internal/gomodcheck/gomodcheck.go`:
  - `rerootReplaces` and `rerootReplaceLine` take the main checkout root and the worktree root along with the main-checkout module directory, and apply the in-repo/out-of-repo split above, in both the one-line and block forms of replace.
  - `RerootModfile` and `Run` take the two roots and pass them through.
  - `Result.Rerooted` (and the second return of `RerootModfile`) lists only the out-of-repo relative paths, the ones a plain `go mod tidy` in the worktree would not resolve.
  - The package doc comment and the doc comments on the changed functions describe the split.
- `internal/verifycmd/gomod.go`: `runGoModChecks` passes `root` and `main` (it already has both) to `gomodcheck.Run`. `goModFailure` keeps its "relative replace paths … resolve from the main checkout's location" note, which now names only out-of-repo paths and is left out when there are none. The doc comment on `runGoModChecks` reflects the split.

### Tests

- `internal/gomodcheck/gomodcheck_test.go`:
  - Extend `TestRerootReplaces` so the input has in-repo and out-of-repo paths in both the one-line and block forms. It asserts each rewrite and that the returned list holds only the out-of-repo paths.
  - Add a `Run` test that builds a real git repository with modules `lib` and `app` (`app` replaces `lib` with `../lib`), adds a linked worktree, and on the worktree drops a requirement from `lib/go.mod` and re-tidies `app/go.mod`. `Run` on the worktree's `app` is tidy. With an untidy `app/go.mod` on the worktree, `Run` is not tidy. Use only local modules so the test needs no network.
  - Add a `Run` test where an in-repo replace target exists in the main checkout but not in the worktree. The verdict is not tidy, and Detail names the replacement directory.
  - Keep `TestRun_RerootsRelativeReplaceToMainCheckout` as the out-of-repo case, adjusted to the new signature.
- `internal/verifycmd`: a test of `goModFailure` that the replace note appears only when `Result.Rerooted` is non-empty.

### Checking against E-2709

After the build and install from this worktree, run `endless task verify` (or the verify suite) in go-tealeaves' E-2709 worktree with its go.mod files unchanged. The rows for `teatext/examples` and `site/examples` pass.
