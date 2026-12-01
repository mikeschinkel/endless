## Objective

Make verify's built-in "go.mod is tidy without go.work" row resolve a relative replace path that points inside the repository against the worktree (the tree being landed), not the main checkout's working tree. A replace that points outside the repository keeps resolving from the main checkout's depth, as now.

## What goes wrong today

`gomodcheck.RerootModfile` (internal/gomodcheck/gomodcheck.go) rewrites every `./` or `../` replace path to the absolute path it resolves to from the module's counterpart directory in the **main checkout**. That is right for a replace that leaves the repository (endless's `../go-cliutil`-style sibling replaces, whose depth differs inside a worktree), and it is why the rewrite exists. But for a replace that stays inside the repository, it points the check at main's pre-land copy of that module instead of the branch's.

So a branch that changes an in-repo module's requirements, where another in-repo module replaces it, fails the row even though its go.mod files are tidy, and no edit on the branch can make it pass: the row compares the branch's go.mod against main's old dependency graph. After the land the same row would pass.

Reproduced in go-tealeaves on E-2709 (2026-12-01). E-2709 drops `golang.design/x/clipboard` from teatext and re-tidies `teatext/examples` and `site/examples`, which replace teatext with `../` and `../../teatext`. `GOWORK=off go mod tidy -diff` in the worktree reports no diff for either. The verify rows for those two modules fail, asking to add `golang.design/x/clipboard v0.7.0 // indirect` back (plus x/exp/shiny, x/image, x/mobile), because they read main's teatext/go.mod, which still requires it. The row's own message says: "This module's relative replace paths (../, ../../teacolor, ../../teautils) resolve from the main checkout's location, not the worktree's". E-2709 cannot record a passing verify until this is fixed.

go-tealeaves' example modules replace every in-repo module they build (ED-1643), so every go-tealeaves task that changes a `tea*` module's requirements hits this.

## Where the assumption came from

E-2569's plan rejected a temporary checkout of the branch at main's depth because "the -modfile rewrite gets the same resolution for free". That holds for paths that leave the repository, but not for paths inside it: those resolve to main's working tree, not the branch.

## Success criteria

- A relative replace whose target lies inside the repository resolves under the worktree root at the same relative path; one whose target lies outside keeps resolving from the main checkout's depth.
- E-2709's worktree passes the row for teatext/examples and site/examples without any change to its go.mod files, and a branch with a truly untidy example go.mod still fails.
- gomodcheck's tests cover both cases, in both the one-line and block forms of replace.
- The failing row's remedy text stays accurate for both cases.
