package events_test

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/events"
	"github.com/mikeschinkel/endless/internal/kairos"
)

// E-2797 (ED-1707): an emit whose ledger root is a main checkout off its
// default branch is refused at the append, before the database COMMIT, so
// nothing is recorded anywhere.

func gitAt(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	for _, kv := range os.Environ() {
		if !strings.HasPrefix(kv, "GIT_") {
			cmd.Env = append(cmd.Env, kv)
		}
	}
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %s: %v: %s", strings.Join(args, " "), err, out)
	}
	return strings.TrimSpace(string(out))
}

func TestApply_OffDefaultRefusesAndRecordsNothing(t *testing.T) {
	db := withExecutorDB(t)
	seedEpicAndChild(t, db, 700, 701, "ready")

	root := t.TempDir()
	gitAt(t, root, "init", "-q", "-b", "main")
	gitAt(t, root, "config", "user.email", "test@example.com")
	gitAt(t, root, "config", "user.name", "Test")
	gitAt(t, root, "config", "commit.gpgsign", "false")
	if err := os.WriteFile(filepath.Join(root, "README"), []byte("hi\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	gitAt(t, root, "add", "README")
	gitAt(t, root, "commit", "-q", "-m", "init")
	gitAt(t, root, "checkout", "-q", "-b", "feature")
	mainTip := gitAt(t, root, "rev-parse", "main")
	featureTip := gitAt(t, root, "rev-parse", "feature")

	w, err := events.NewWriter(root, "a7f3")
	if err != nil {
		t.Fatalf("NewWriter: %v", err)
	}
	tx, err := events.BeginWrite()
	if err != nil {
		t.Fatalf("BeginWrite: %v", err)
	}
	_, err = tx.Apply(events.Emit{
		Event:  newStatusChangedEvent(t, 701, "ready", "confirmed"),
		Writer: w, Clock: kairos.NewClock(0xa7f3),
	})
	if !errors.Is(err, events.ErrNotOnDefaultBranch) {
		t.Fatalf("Apply err = %v, want ErrNotOnDefaultBranch", err)
	}
	var ve *events.VoidedError
	if errors.As(err, &ve) {
		t.Errorf("a refused append was reported as a voiding: %v", err)
	}

	var status string
	if err := db.QueryRow("SELECT status FROM tasks WHERE id = 701").Scan(&status); err != nil {
		t.Fatal(err)
	}
	if status != "ready" {
		t.Errorf("task status = %q after a refused emit, want ready", status)
	}
	read, err := events.ReadAllEvents(root)
	if err != nil {
		t.Fatal(err)
	}
	if len(read) != 0 {
		t.Errorf("ledger holds %d lines after a refused emit, want none", len(read))
	}
	if got := gitAt(t, root, "rev-parse", "main"); got != mainTip {
		t.Error("the default branch got a commit")
	}
	if got := gitAt(t, root, "rev-parse", "feature"); got != featureTip {
		t.Error("the checked-out branch got a commit")
	}

	next, err := events.BeginWrite()
	if err != nil {
		t.Fatalf("BeginWrite after a refused emit: %v", err)
	}
	next.Rollback()
}
