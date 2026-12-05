package docsweep

import (
	"path/filepath"
	"testing"

	"github.com/mikeschinkel/endless/internal/docmirror"
	"github.com/mikeschinkel/endless/internal/monitor"
)

// E-2684: with the main checkout on a branch other than the default, the sweep
// rewrites nothing, and a correction's mirrors reach the default branch without
// touching the checkout.

func checkoutFeature(t *testing.T, root string) (tip, status string) {
	t.Helper()
	mustGit(t, root, "checkout", "-q", "-b", "feature")
	write(t, filepath.Join(root, "feature.txt"), "feature\n")
	mustGit(t, root, "add", "feature.txt")
	mustGit(t, root, "commit", "-q", "-m", "feature commit")
	return mustGit(t, root, "rev-parse", "HEAD"), mustGit(t, root, "status", "--porcelain", "--untracked-files=all")
}

func TestSweepStandsDownOffTheDefaultBranch(t *testing.T) {
	root := newRepo(t)
	db := newDB(t, root)
	seedTask(t, db, 7, "the plan\n", "", "")
	tip, status := checkoutFeature(t, root)
	mainBefore := mustGit(t, root, "rev-parse", "main")

	result := sweep(t, root)
	if !result.OffDefaultBranch || result.Total() != 0 {
		t.Errorf("result = %+v, want a skipped pass", result)
	}
	if exists(filepath.Join(root, docmirror.TaskDocPath(7, "plan"))) {
		t.Error("the sweep wrote a mirror into the feature branch's checkout")
	}
	if got := mustGit(t, root, "rev-parse", "HEAD"); got != tip {
		t.Error("feature got a commit")
	}
	if got := mustGit(t, root, "rev-parse", "main"); got != mainBefore {
		t.Error("main got a commit from a skipped pass")
	}
	if got := mustGit(t, root, "status", "--porcelain", "--untracked-files=all"); got != status {
		t.Errorf("checkout changed: %q -> %q", status, got)
	}
}

func TestRewriteMirrorsReachesTheDefaultBranchFromAnotherBranch(t *testing.T) {
	root := newRepo(t)
	db := newDB(t, root)
	seedTask(t, db, 7, "the plan\n", "", "")
	tip, status := checkoutFeature(t, root)

	if _, err := RewriteMirrors(monitor.ProjectRef{ID: 1, Root: root}, []int64{7}, nil); err != nil {
		t.Fatalf("RewriteMirrors: %v", err)
	}
	rel := docmirror.TaskDocPath(7, "plan")
	if got := mustGit(t, root, "show", "main:"+rel); got != "the plan" {
		t.Errorf("main holds %q, want the plan", got)
	}
	if got := mustGit(t, root, "rev-parse", "HEAD"); got != tip {
		t.Error("feature got a commit")
	}
	if got := mustGit(t, root, "status", "--porcelain", "--untracked-files=all"); got != status {
		t.Errorf("checkout changed: %q -> %q", status, got)
	}
}
