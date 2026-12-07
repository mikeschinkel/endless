package events

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/refusal"
)

// E-2797 (ED-1707): a project's main checkout stays on its default branch, so
// the ledger refuses to be written or committed while it is on another one.

// ledgerRepo is a git repo on main whose ledger has one committed line, and a
// writer over it.
func ledgerRepo(t *testing.T) (root string, w *Writer) {
	t.Helper()
	root, segRel := initRepo(t)
	mustGit(t, root, "add", segRel)
	mustGit(t, root, "commit", "-q", "-m", "seed ledger")
	w, err := NewWriter(root, "a7f3")
	if err != nil {
		t.Fatalf("NewWriter: %v", err)
	}
	return root, w
}

func segmentBytes(t *testing.T, root string, w *Writer) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(root, ".endless", LedgerDirName, w.CurrentSegment()))
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// wantOffDefaultRefusal checks err is the off-default refusal and that it
// names the root, both branches and the command that switches back.
func wantOffDefaultRefusal(t *testing.T, err error, root, current string) {
	t.Helper()
	if !errors.Is(err, ErrNotOnDefaultBranch) {
		t.Fatalf("err = %v, want ErrNotOnDefaultBranch", err)
	}
	var re *refusal.Error
	if !errors.As(err, &re) {
		t.Fatalf("err = %T %v, want a refusal", err, err)
	}
	msg := err.Error()
	for _, want := range []string{root, current, "main", "git -C " + root + " switch main"} {
		if !strings.Contains(msg, want) {
			t.Errorf("refusal %q does not mention %q", msg, want)
		}
	}
}

func TestWriter_AppendRefusesOffDefault(t *testing.T) {
	root, w := ledgerRepo(t)
	featureTip, status := offDefault(t, root)
	mainTip := mustGit(t, root, "rev-parse", "main")
	before := segmentBytes(t, root, w)

	_, err := w.AppendOffset([]byte(`{"v":"1","kind":"task.updated"}`))
	wantOffDefaultRefusal(t, err, root, "feature")

	if got := segmentBytes(t, root, w); got != before {
		t.Errorf("segment changed after a refused append:\n%s", got)
	}
	if got := mustGit(t, root, "rev-parse", "HEAD"); got != featureTip {
		t.Error("the checked-out branch got a commit")
	}
	if got := mustGit(t, root, "rev-parse", "main"); got != mainTip {
		t.Error("the default branch got a commit")
	}
	if got := mustGit(t, root, "status", "--porcelain=v1", "--untracked-files=all"); got != status {
		t.Errorf("status changed:\nbefore %q\nafter  %q", status, got)
	}
	// The lock is released, so a writer can append once the root is back.
	mustGit(t, root, "stash", "push", "-q", "--include-untracked")
	mustGit(t, root, "checkout", "-q", "main")
	if _, err := w.AppendOffset([]byte(`{"v":"1","kind":"task.updated"}`)); err != nil {
		t.Fatalf("append on the default branch: %v", err)
	}
}

func TestWriter_BeginRunRefusesOnDetachedHead(t *testing.T) {
	root, w := ledgerRepo(t)
	mustGit(t, root, "checkout", "-q", "--detach")
	err := w.BeginRun()
	wantOffDefaultRefusal(t, err, root, "a detached HEAD")
	if w.inRun || w.lockFD != nil {
		t.Error("a refused BeginRun left the run open or the lock held")
	}
}

func TestWriter_AppendOnDefaultBranchWritesAsBefore(t *testing.T) {
	root, w := ledgerRepo(t)
	before := segmentBytes(t, root, w)
	off, err := w.AppendOffset([]byte(`{"v":"1","kind":"task.updated"}`))
	if err != nil {
		t.Fatalf("append: %v", err)
	}
	if off != int64(len(before)) {
		t.Errorf("offset = %d, want %d", off, len(before))
	}
}

func TestCommitLedgerSegment_RefusesOffDefaultAndLeavesLinesOnDisk(t *testing.T) {
	root, w := ledgerRepo(t)
	segRel := filepath.Join(".endless", LedgerDirName, w.CurrentSegment())
	// The line is appended on the default branch; the checkout then moves off
	// it before the commit, which is the window the segment commit guards.
	if _, err := w.AppendOffset([]byte(`{"v":"1","kind":"task.updated"}`)); err != nil {
		t.Fatalf("append: %v", err)
	}
	appended := segmentBytes(t, root, w)
	mainTip := mustGit(t, root, "rev-parse", "main")
	mustGit(t, root, "checkout", "-q", "-b", "feature")

	err := CommitLedgerSegment(root, segRel)
	wantOffDefaultRefusal(t, err, root, "feature")

	if got := mustGit(t, root, "rev-parse", "HEAD"); got != mainTip {
		t.Error("the checked-out branch got a commit")
	}
	if got := segmentBytes(t, root, w); got != appended {
		t.Error("the appended lines are no longer on disk")
	}
	if got := mustGit(t, root, "diff", "--name-only", "--", segRel); got != filepath.ToSlash(segRel) {
		t.Errorf("unstaged changes = %q, want the segment modified and uncommitted", got)
	}

	// Back on the default branch, the next ledger commit takes the lines.
	mustGit(t, root, "checkout", "-q", "main")
	if err := CommitLedgerSegment(root, segRel); err != nil {
		t.Fatalf("commit on the default branch: %v", err)
	}
	if got := showAt(t, root, "main", segRel); got+"\n" != appended {
		t.Errorf("main's segment = %q, want %q", got, appended)
	}
}
