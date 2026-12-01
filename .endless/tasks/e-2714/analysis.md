## Why the rewrite splits by repository boundary

E-2569 rewrites relative replace paths against the main checkout because a worktree sits several directories deeper than main, so a path that leaves the repository (`../go-cliutil`) resolves to a different place, usually nowhere, from the worktree. That reason holds only for paths that leave the repository. A path that stays inside the repository has the same meaning from either tree, and only the worktree holds the branch's version of the target module. Resolving it against main checks the branch against main's pre-land copy, so a branch that changes an in-repo module's requirements fails the row even when every go.mod on it is tidy, and no edit on the branch can fix that.

Reproduced on go-tealeaves' E-2709 worktree. `teatext/examples/go.mod` replaces teatext with `../`, and teacolor and teautils with `../../teacolor` and `../../teautils`. The branch drops `golang.design/x/clipboard` from `teatext/go.mod` and its indirect lines from `teatext/examples/go.mod`:

- `GOWORK=off go mod tidy -diff` in the worktree's `teatext/examples`: exit 0.
- The same with `-modfile` and the replaces pointed at the main checkout (what the row does today): exit 1, asking to add back `golang.design/x/clipboard v0.7.0 // indirect` and the x/exp/shiny, x/image and x/mobile lines.
- The same with the replaces pointed at the worktree: exit 0.

## Why "inside" is judged from the main-checkout resolution

The path is resolved from the module's directory in the main checkout and tested against the main checkout root. Both depths are the real ones there, so `..` segments land where they would on main after the land. Resolving from the worktree instead would put out-of-repo paths under `.endless/worktrees/...`, and the worktree itself lies under the main root, so a containment test against the worktree root would be harder to get right.

## No fallback for an in-repo target missing from the worktree

A replace target that lies under the main root but is missing from the worktree is either a module the branch deleted or moved (main breaks after the land, so failing is correct) or a directory that exists in main's working tree but that the repository does not hold. Mike decided Endless should steer users toward sensible replace use rather than accommodate the second case, so the row fails in both and no fallback to main is added.

## Rejected

- Fall back to main when the worktree target is missing: the row would pass a branch that deletes a replaced module, and main's build would break after the land.
- Fall back only for targets git does not track: this accommodates replaces into untracked directories, which Mike ruled out.
- Check out the branch at main's depth in a temporary directory: E-2569 already rejected this, and the split rewrite gets the same resolution with no checkout.
