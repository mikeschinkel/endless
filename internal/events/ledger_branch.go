package events

// The ledger stays on the default branch (E-2797, ED-1707).
//
// A project's main checkout stays on its default branch, and Endless refuses to
// act on a project whose main checkout is on another one. E-2684 enforces that
// when a command starts and in the Claude Code hook, but neither is where the
// ledger is written: a command run from one project can write another
// project's ledger, endless-go can be called directly, and a `git switch` can
// land between an append and its commit. So the ledger enforces it itself, at
// the two points every ledger write passes — the append, under the ledger
// lock, and the segment commit — and refuses rather than putting a ledger line
// or commit on another branch.

import (
	"fmt"
	"strings"

	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/refusal"
)

// requireLedgerOnDefaultBranch refuses when ledgerRoot is a main checkout with
// a branch other than its default, or a detached HEAD, checked out.
//
// It stands aside where the branch is not its question: in a sandbox, whose
// ledger is disposable and never committed; outside git, where the commit
// refuses on its own; and in a linked worktree, which ensureMainCheckout
// refuses at the commit for a different reason (a wrongly registered root).
func requireLedgerOnDefaultBranch(ledgerRoot string) error {
	if monitor.IsSandboxActive() {
		return nil
	}
	out, err := runGitOutput(ledgerRoot, "rev-parse", "--git-dir", "--git-common-dir")
	if err != nil {
		return nil
	}
	dirs := strings.Fields(out)
	if len(dirs) != 2 || dirs[0] != dirs[1] {
		return nil
	}
	current, def, off, err := OffDefaultBranch(ledgerRoot)
	if err != nil || !off {
		return err
	}
	return offDefaultLedgerRefusal(ledgerRoot, current, def)
}

// offDefaultLedgerRefusal is the refusal for a ledger write or commit while the
// main checkout is off its default branch. Worded as the CLI's startup refusal
// is, so the two read as one rule.
func offDefaultLedgerRefusal(root, current, def string) error {
	label := current
	if label == "" {
		label = "a detached HEAD"
	}
	return refusal.Report(
		fmt.Sprintf("%s is on %s, not its default branch %s, so Endless did not write its ledger. "+
			"Endless keeps a project root on its default branch; switch it back and retry: git -C %s switch %s",
			root, label, def, root, def),
		fmt.Sprintf("whether to switch %s back to %s (`git -C %s switch %s`)", root, def, root, def),
	).Cause(fmt.Errorf("%w (%s)", ErrNotOnDefaultBranch, def))
}
