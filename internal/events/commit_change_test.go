package events

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// E-2684: an auto-commit lands on the default branch whatever the main
// checkout has checked out, and off the default branch it leaves the checkout
// exactly as it found it.

const changeDoc = ".endless/tasks/e-7/plan.md"

// offDefault puts root's main checkout on a fresh branch `feature`, with a
// commit of its own, an unstaged edit and a staged file, so a test can tell
// whether any of them was touched. Returns the status snapshot to compare.
func offDefault(t *testing.T, root string) (featureTip, status string) {
	t.Helper()
	mustGit(t, root, "checkout", "-q", "-b", "feature")
	writeAt(t, root, "feature.txt", "feature work\n")
	mustGit(t, root, "add", "feature.txt")
	mustGit(t, root, "commit", "-q", "-m", "feature commit")
	writeAt(t, root, "README", "edited, not staged\n")
	writeAt(t, root, "staged.txt", "staged, not committed\n")
	mustGit(t, root, "add", "staged.txt")
	return mustGit(t, root, "rev-parse", "HEAD"), mustGit(t, root, "status", "--porcelain=v1", "--untracked-files=all")
}

func showAt(t *testing.T, root, rev, path string) string {
	t.Helper()
	return mustGit(t, root, "show", rev+":"+path)
}

func TestCommitChanges_OnDefaultBranchWritesAndCommits(t *testing.T) {
	root, _ := initRepo(t)
	if err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "plan v1\n"}},
		CommitOptions{Subject: "Endless: add plan for E-7", AmendGlob: DocAmendGlob([]string{changeDoc})}); err != nil {
		t.Fatalf("CommitChanges: %v", err)
	}
	if got := mustGit(t, root, "log", "-1", "--format=%s"); got != "Endless: add plan for E-7" {
		t.Errorf("subject = %q", got)
	}
	if data, err := os.ReadFile(filepath.Join(root, changeDoc)); err != nil || string(data) != "plan v1\n" {
		t.Errorf("working tree holds %q (%v), want the new content", data, err)
	}
	if st := mustGit(t, root, "status", "--porcelain", "--", ".endless/tasks"); st != "" {
		t.Errorf("status after commit = %q, want clean", st)
	}
}

func TestCommitChanges_OnDefaultBranchCarriesBodyAndNeverAmendsWithoutGlob(t *testing.T) {
	root, _ := initRepo(t)
	for i, content := range []string{"one\n", "two\n"} {
		if err := CommitChanges(root, []Change{{Path: ".endless/verbs.jsonl", Op: ChangeReplace, Content: content}},
			CommitOptions{Subject: "Endless: register verb 'x'", Body: "why"}); err != nil {
			t.Fatalf("CommitChanges #%d: %v", i, err)
		}
	}
	if n := mustGit(t, root, "rev-list", "--count", "HEAD"); n != "3" {
		t.Errorf("commit count = %s, want 3 (init plus two, neither amended)", n)
	}
	if body := mustGit(t, root, "log", "-1", "--format=%b"); body != "why" {
		t.Errorf("body = %q, want %q", body, "why")
	}
}

func TestCommitChanges_OffDefaultReplaceLandsOnDefaultOnly(t *testing.T) {
	root, _ := initRepo(t)
	mainBefore := mustGit(t, root, "rev-parse", "main")
	featureTip, status := offDefault(t, root)

	if err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "plan v1\n"}},
		CommitOptions{Subject: "Endless: add plan for E-7", AmendGlob: DocAmendGlob([]string{changeDoc})}); err != nil {
		t.Fatalf("CommitChanges: %v", err)
	}

	if parent := mustGit(t, root, "rev-parse", "main~1"); parent != mainBefore {
		t.Errorf("main~1 = %s, want the old tip %s (a new commit, not an amend)", parent, mainBefore)
	}
	if got := showAt(t, root, "main", changeDoc); got != "plan v1" {
		t.Errorf("main holds %q, want the new content", got)
	}
	if names := mustGit(t, root, "show", "--name-only", "--format=", "main"); names != changeDoc {
		t.Errorf("main's commit carries %q, want only %q", names, changeDoc)
	}
	if got := mustGit(t, root, "rev-parse", "HEAD"); got != featureTip {
		t.Errorf("feature moved: HEAD=%s, want %s", got, featureTip)
	}
	if got := mustGit(t, root, "status", "--porcelain=v1", "--untracked-files=all"); got != status {
		t.Errorf("checkout changed:\nbefore:\n%s\nafter:\n%s", status, got)
	}
	if _, err := os.Stat(filepath.Join(root, changeDoc)); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("the change was written into the working tree (stat err %v)", err)
	}
}

func TestCommitChanges_OffDefaultAppendKeepsDefaultBranchLines(t *testing.T) {
	root, _ := initRepo(t)
	const lessons = ".endless/LESSONS.md"
	if err := CommitChanges(root, []Change{{Path: lessons, Op: ChangeAppend, Header: "# Lessons\n", Content: "- one\n"}},
		CommitOptions{Subject: "lesson: one"}); err != nil {
		t.Fatalf("first append: %v", err)
	}
	if err := CommitChanges(root, []Change{{Path: lessons, Op: ChangeAppend, Content: "- two"}},
		CommitOptions{Subject: "lesson: two"}); err != nil {
		t.Fatalf("second append: %v", err)
	}
	_, status := offDefault(t, root)
	// The checked-out branch's copy diverges from main's: an append built from
	// it would drop main's lines.
	writeAt(t, root, lessons, "# Lessons\n- feature only\n")
	status = mustGit(t, root, "status", "--porcelain=v1", "--untracked-files=all")

	if err := CommitChanges(root, []Change{{Path: lessons, Op: ChangeAppend, Content: "- three\n"}},
		CommitOptions{Subject: "lesson: three"}); err != nil {
		t.Fatalf("off-default append: %v", err)
	}
	if got, want := showAt(t, root, "main", lessons), "# Lessons\n- one\n- two\n- three"; got != want {
		t.Errorf("main holds %q, want %q", got, want)
	}
	if got := mustGit(t, root, "status", "--porcelain=v1", "--untracked-files=all"); got != status {
		t.Errorf("checkout changed:\nbefore:\n%s\nafter:\n%s", status, got)
	}
	if data, _ := os.ReadFile(filepath.Join(root, lessons)); string(data) != "# Lessons\n- feature only\n" {
		t.Errorf("working-tree copy changed to %q", data)
	}
}

func TestCommitChanges_OffDefaultAppendStartsMissingFileWithHeader(t *testing.T) {
	root, _ := initRepo(t)
	offDefault(t, root)
	if err := CommitChanges(root, []Change{{Path: ".endless/LESSONS.md", Op: ChangeAppend, Header: "# Lessons\n", Content: "- one\n"}},
		CommitOptions{Subject: "lesson: one"}); err != nil {
		t.Fatalf("CommitChanges: %v", err)
	}
	if got := showAt(t, root, "main", ".endless/LESSONS.md"); got != "# Lessons\n- one" {
		t.Errorf("main holds %q", got)
	}
}

func TestCommitChanges_OffDefaultReplaceAndDelete(t *testing.T) {
	root, _ := initRepo(t)
	if err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "old\n"}},
		CommitOptions{Subject: "Endless: add plan for E-7"}); err != nil {
		t.Fatalf("seed: %v", err)
	}
	offDefault(t, root)
	if err := CommitChanges(root, []Change{
		{Path: changeDoc, Op: ChangeDelete},
		{Path: ".endless/tasks/e-7/outcome.md", Op: ChangeReplace, Content: "done\n"},
	}, CommitOptions{Subject: "Endless: move"}); err != nil {
		t.Fatalf("CommitChanges: %v", err)
	}
	if out := mustGit(t, root, "ls-tree", "-r", "--name-only", "main", ".endless/tasks/e-7"); out != ".endless/tasks/e-7/outcome.md" {
		t.Errorf("main's e-7 directory = %q, want only outcome.md", out)
	}
}

func TestCommitChanges_OffDefaultNoChangeMakesNoCommit(t *testing.T) {
	root, _ := initRepo(t)
	if err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "same\n"}},
		CommitOptions{Subject: "Endless: add plan for E-7"}); err != nil {
		t.Fatalf("seed: %v", err)
	}
	offDefault(t, root)
	before := mustGit(t, root, "rev-parse", "main")
	if err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "same\n"}},
		CommitOptions{Subject: "Endless: update plan for E-7"}); err != nil {
		t.Fatalf("CommitChanges: %v", err)
	}
	if after := mustGit(t, root, "rev-parse", "main"); after != before {
		t.Errorf("main moved for an identical file: %s -> %s", before, after)
	}
}

// TestCommitChanges_OffDefaultRetriesWhenTheBranchMoves: another writer moves
// main between the tip being read and update-ref. The commit is rebuilt on the
// new tip, and both writers' changes end up on main.
func TestCommitChanges_OffDefaultRetriesWhenTheBranchMoves(t *testing.T) {
	root, _ := initRepo(t)
	offDefault(t, root)
	noSleep(t)

	raced := false
	prev := beforeUpdateRefFn
	beforeUpdateRefFn = func() {
		if raced {
			return
		}
		raced = true
		// The other writer: a commit on main made the same way, without the
		// checkout.
		if err := CommitChanges(root, []Change{{Path: "other.txt", Op: ChangeReplace, Content: "other\n"}},
			CommitOptions{Subject: "other writer"}); err != nil {
			t.Errorf("other writer: %v", err)
		}
	}
	t.Cleanup(func() { beforeUpdateRefFn = prev })

	if err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "mine\n"}},
		CommitOptions{Subject: "Endless: add plan for E-7"}); err != nil {
		t.Fatalf("CommitChanges: %v", err)
	}
	if !raced {
		t.Fatal("the race hook never ran")
	}
	if got := showAt(t, root, "main", "other.txt"); got != "other" {
		t.Errorf("main lost the other writer's file: %q", got)
	}
	if got := showAt(t, root, "main", changeDoc); got != "mine" {
		t.Errorf("main lost this writer's file: %q", got)
	}
	if got := mustGit(t, root, "log", "-2", "--format=%s", "main"); got != "Endless: add plan for E-7\nother writer" {
		t.Errorf("main's last two subjects = %q", got)
	}
}

func TestCommitDocPaths_RefusesOffDefault(t *testing.T) {
	root, _ := initRepo(t)
	offDefault(t, root)
	writeAt(t, root, changeDoc, "x\n")
	before := mustGit(t, root, "rev-parse", "HEAD")
	err := CommitDocPaths(root, []string{changeDoc}, "Endless: reconcile document mirrors")
	if !errors.Is(err, ErrNotOnDefaultBranch) {
		t.Fatalf("err = %v, want ErrNotOnDefaultBranch", err)
	}
	if after := mustGit(t, root, "rev-parse", "HEAD"); after != before {
		t.Error("the checked-out branch got a commit")
	}
}

func TestCommitChanges_RefusesARelativeEscape(t *testing.T) {
	root, _ := initRepo(t)
	err := CommitChanges(root, []Change{{Path: "../outside", Op: ChangeReplace}}, CommitOptions{Subject: "x"})
	if err == nil || !strings.Contains(err.Error(), "repo-relative") {
		t.Fatalf("err = %v, want a repo-relative refusal", err)
	}
}

func TestCommitChanges_OutsideGitWritesTheFileAndRefusesTheCommit(t *testing.T) {
	root := t.TempDir()
	err := CommitChanges(root, []Change{{Path: changeDoc, Op: ChangeReplace, Content: "plan\n"}},
		CommitOptions{Subject: "Endless: add plan for E-7"})
	if err == nil || !strings.Contains(err.Error(), "not a git work tree") {
		t.Fatalf("err = %v, want the not-a-git-work-tree refusal", err)
	}
	if data, rerr := os.ReadFile(filepath.Join(root, changeDoc)); rerr != nil || string(data) != "plan\n" {
		t.Errorf("file holds %q (%v), want it written anyway", data, rerr)
	}
}

func TestOffDefaultBranch_ReportsTheCheckedOutBranch(t *testing.T) {
	root, _ := initRepo(t)
	if _, _, off, err := OffDefaultBranch(root); err != nil || off {
		t.Fatalf("on default: off=%v err=%v", off, err)
	}
	offDefault(t, root)
	cur, def, off, err := OffDefaultBranch(root)
	if err != nil || !off || cur != "feature" || def != "main" {
		t.Fatalf("got cur=%q def=%q off=%v err=%v", cur, def, off, err)
	}
	mustGit(t, root, "checkout", "-q", "--detach")
	if cur, _, off, _ = OffDefaultBranch(root); !off || cur != "" {
		t.Fatalf("detached: cur=%q off=%v", cur, off)
	}
}
