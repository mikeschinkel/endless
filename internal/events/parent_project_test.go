// Black-box tests for the same-project parent invariant (E-2216): a task's
// parent is in the task's own project. Every writer of tasks.parent_id runs it.
package events_test

import (
	"database/sql"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/events"
)

const crossProjectErrFragment = "must share a project"

// withTwoProjects adds a second project, "other", beside withExecutorDB's
// "test", and creates task 950 in "other" as the foreign parent.
func withTwoProjects(t *testing.T) *sql.DB {
	t.Helper()
	db := withExecutorDB(t)
	if _, err := db.Exec(
		`INSERT INTO projects (id, name, path, status, created_at, updated_at)
		 VALUES (2, 'other', '/tmp/other', 'active', '2026-05-30T00:00:00', '2026-05-30T00:00:00')`,
	); err != nil {
		t.Fatalf("seed second project: %v", err)
	}
	foreign := newTaskCreatedEvent(t, 950, "foreign parent")
	foreign.Project = "other"
	if _, err := events.Execute(foreign, nil); err != nil {
		t.Fatalf("seed foreign parent: %v", err)
	}
	return db
}

func wantCrossProjectRefusal(t *testing.T, err error) {
	t.Helper()
	if err == nil || !strings.Contains(err.Error(), crossProjectErrFragment) {
		t.Fatalf("Execute: want rejection containing %q, got %v", crossProjectErrFragment, err)
	}
	for _, name := range []string{"test", "other", "E-950"} {
		if !strings.Contains(err.Error(), name) {
			t.Errorf("refusal %q does not name %s", err, name)
		}
	}
}

func TestExecute_Created_RejectsCrossProjectParent(t *testing.T) {
	db := withTwoProjects(t)
	parent := int64(950)
	evt := withParent(t, newTaskCreatedEvent(t, 951, "child"), &parent)

	_, err := events.Execute(evt, nil)
	wantCrossProjectRefusal(t, err)
	var n int
	if err := db.QueryRow("SELECT count(*) FROM tasks WHERE id = 951").Scan(&n); err != nil || n != 0 {
		t.Errorf("task 951 rows = %d (err %v), want 0", n, err)
	}
}

func TestExecute_Moved_RejectsCrossProjectParent(t *testing.T) {
	db := withTwoProjects(t)
	seedTaskTree(t, [][2]int64{{952, 0}})

	_, err := events.Execute(moveEvent(t, 952, 950), nil)
	wantCrossProjectRefusal(t, err)
	if got := parentOf(t, db, 952); got != 0 {
		t.Errorf("task 952 parent = %d, want 0 (unchanged)", got)
	}
}

func TestExecute_FieldsUpdated_RejectsCrossProjectParent(t *testing.T) {
	db := withTwoProjects(t)
	seedTaskTree(t, [][2]int64{{953, 0}})

	evt := fieldsUpdatedEvent(t, 953, map[string]any{"parent_id": float64(950)})
	_, err := events.Execute(evt, nil)
	wantCrossProjectRefusal(t, err)
	if got := parentOf(t, db, 953); got != 0 {
		t.Errorf("task 953 parent = %d, want 0 (unchanged)", got)
	}
}

// A same-project parent, and detaching to root, are untouched by the guard.
func TestExecute_SameProjectParentAllowed(t *testing.T) {
	db := withTwoProjects(t)
	seedTaskTree(t, [][2]int64{{954, 0}, {955, 954}, {956, 0}})

	if _, err := events.Execute(moveEvent(t, 955, 956), nil); err != nil {
		t.Fatalf("same-project move: %v", err)
	}
	if got := parentOf(t, db, 955); got != 956 {
		t.Errorf("task 955 parent = %d, want 956", got)
	}
	if _, err := events.Execute(moveEvent(t, 955, 0), nil); err != nil {
		t.Fatalf("move to root: %v", err)
	}
}
