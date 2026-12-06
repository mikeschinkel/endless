package hookcmd

import (
	"encoding/json"
	"fmt"
	"path/filepath"

	"github.com/mikeschinkel/endless/internal/events"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/refusal"
)

// rootOffDefaultFn reports whether a project root is off its default branch.
// A variable so a test can name the answer without a repository.
var rootOffDefaultFn = events.OffDefaultBranch

// projectRootFn resolves a project's root; a variable for tests.
var projectRootFn = monitor.ProjectPath

// enforceRootOnDefaultBranch blocks every tool call while the project's main
// checkout is off its default branch (E-2684 P19).
//
// Endless keeps a project root on its default branch: every branch of work has
// a task worktree, and Endless's own commits land on the default branch. A root
// left on another branch is a state the user made, by hand, so only the user
// decides to undo it. The one call let through is the undo itself, a Bash
// `git switch <default>` or `git checkout <default>` run in the root, which the
// agent makes once the user tells it to.
func enforceRootOnDefaultBranch(projectID int64, payload claudePayload) {
	if e := rootOffDefaultRefusal(projectID, payload); e != nil {
		blockToolUse(e)
	}
}

// rootOffDefaultRefusal is enforceRootOnDefaultBranch without the side effect.
func rootOffDefaultRefusal(projectID int64, payload claudePayload) *refusal.Error {
	root, err := projectRootFn(projectID)
	if err != nil || root == "" {
		return nil
	}
	current, def, off, err := rootOffDefaultFn(root)
	if err != nil || !off {
		return nil
	}
	if payload.ToolName == "Bash" {
		var input toolInputBash
		if json.Unmarshal(payload.ToolInput, &input) == nil &&
			switchesRootTo(input.Command, payload.CWD, root, def) {
			return nil
		}
	}
	label := current
	if label == "" {
		label = "a detached HEAD"
	}
	switchCmd := fmt.Sprintf("git -C %s switch %s", root, def)
	// REPORT: the root was moved by hand, so moving it back is the user's call.
	return refusal.Report(
		fmt.Sprintf("BLOCKED: the project root %s is on %s, not its default "+
			"branch %s. Nothing ran.", root, label, def),
		fmt.Sprintf("whether to switch the project root back to %s "+
			"(`%s`); run it only when they say so", def, switchCmd),
	).Command("PreToolUse").Text(fmt.Sprintf(
		"BLOCKED: the project root %s is on %s, not its default branch %s.\n\n"+
			"Endless keeps a project root on its default branch, and no tool "+
			"runs until it is back. Switch it back, or tell the agent to:\n"+
			"  %s", root, label, def, switchCmd))
}

// switchesRootTo reports whether cmd does nothing but switch the root to def:
// every simple command in it is a `cd` or a `git switch|checkout def` run in
// root, and at least one is the latter.
func switchesRootTo(cmd, cwd, root, def string) bool {
	root = filepath.Clean(root)
	switched, other := false, false
	ok := walkCommands(cmd, cwd, func(dir string, argv []shellToken, redirs []shellRedir) {
		if len(argv) == 0 {
			return
		}
		switch filepath.Base(argv[0].val) {
		case "cd", "pushd", "popd":
			return
		case "git":
			sub, gdir, rest, workTree := gitSubcommand(dir, argv[1:])
			if (sub == "switch" || sub == "checkout") && workTree == "" &&
				filepath.Clean(gdir) == root && len(rest) == 1 &&
				rest[0].cut < 0 && rest[0].val == def {
				switched = true
				return
			}
		}
		other = true
	})
	return ok && switched && !other
}
