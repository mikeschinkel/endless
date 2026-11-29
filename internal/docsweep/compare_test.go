package docsweep

import (
	"path/filepath"
	"testing"
)

// CompareMirror is what `worktree land` asks of main's modified `.endless/`
// files (E-2703). It must agree with the sweep: match only on identical bytes,
// and never claim a path no column owns.
func TestCompareMirror(t *testing.T) {
	root := t.TempDir()
	db := newDB(t, root)
	seedTask(t, db, 42, "PLAN\n", "", "")
	seedDecision(t, db, 9, "BODY\n")
	write(t, filepath.Join(root, ".endless/tasks/e-42/plan.md"), "PLAN\n")
	write(t, filepath.Join(root, ".endless/decisions/ED-9.md"), "BODY EDITED\n")
	write(t, filepath.Join(root, ".endless/tasks/e-42/verify.toml"), "x\n")

	for rel, want := range map[string]MirrorVerdict{
		".endless/tasks/e-42/plan.md":     MirrorMatches,
		".endless/decisions/ED-9.md":      MirrorDiffers,
		".endless/tasks/e-42/outcome.md":  MirrorDiffers, // absent file, empty column: "" vs missing
		".endless/tasks/e-42/verify.toml": NotAMirror,
		".endless/db-ledger/x.jsonl":      NotAMirror,
	} {
		got, err := CompareMirror(root, rel)
		if err != nil {
			t.Fatalf("CompareMirror(%s): %v", rel, err)
		}
		if got != want {
			t.Errorf("CompareMirror(%s) = %q, want %q", rel, got, want)
		}
	}
}
