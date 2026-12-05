package taskdelivery_test

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"

	_ "modernc.org/sqlite"

	"github.com/mikeschinkel/endless/internal/delivery"
	"github.com/mikeschinkel/endless/internal/schema"
	"github.com/mikeschinkel/endless/internal/taskdelivery"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

func seeded(t *testing.T) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	db.SetMaxOpenConns(1)
	t.Cleanup(func() { db.Close() })
	if err := schema.Migrate(db); err != nil {
		t.Fatal(err)
	}
	return db
}

func project(t *testing.T, db *sql.DB, id int, cfg string) {
	t.Helper()
	root := t.TempDir()
	if cfg != "" {
		if err := os.MkdirAll(filepath.Join(root, ".endless"), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, ".endless", "config.json"), []byte(cfg), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := db.Exec(`INSERT INTO projects (id, name, path) VALUES (?, ?, ?)`, id, filepath.Base(root), root); err != nil {
		t.Fatal(err)
	}
}

func task(t *testing.T, db *sql.DB, id, projectID int, tt tasktype.TaskType, becomes, own any) {
	t.Helper()
	if _, err := db.Exec(`INSERT INTO tasks (id, project_id, title, type_id, becomes_type_id, delivery_id) VALUES (?, ?, 'x', ?, ?, ?)`,
		id, projectID, int(tt), becomes, own); err != nil {
		t.Fatal(err)
	}
}

// TestForTask pins resolution from a real row and config file (E-2787).
func TestForTask(t *testing.T) {
	db := seeded(t)
	project(t, db, 1, "")
	project(t, db, 2, `{"delivery": "upstream", "receiver_uses_endless": "on"}`)
	project(t, db, 3, `{"receiver_uses_endless": "off"}`)
	task(t, db, 10, 1, tasktype.TaskTypeTask, nil, nil)
	task(t, db, 11, 2, tasktype.TaskTypeBug, nil, nil)
	task(t, db, 12, 2, tasktype.TaskTypeResearch, nil, nil)
	task(t, db, 13, 2, tasktype.TaskTypeTask, nil, int(delivery.Land))
	task(t, db, 14, 3, tasktype.TaskTypeTask, nil, int(delivery.PR))
	task(t, db, 15, 1, tasktype.TaskTypePlan, int(tasktype.TaskTypeTask), int(delivery.PR))

	cases := []struct {
		id    int
		want  delivery.Delivery
		src   delivery.Source
		clean bool
	}{
		{10, delivery.Land, delivery.SourceType, false},
		{11, delivery.Upstream, delivery.SourceProject, false}, // the project says its upstream uses Endless
		{12, delivery.Outcome, delivery.SourceType, false},     // research does not allow upstream
		{13, delivery.Land, delivery.SourceTask, false},
		{14, delivery.PR, delivery.SourceTask, true}, // a team without Endless
		{15, delivery.PR, delivery.SourceTask, false},
	}
	for _, c := range cases {
		got, err := taskdelivery.ForTask(db, c.id)
		if err != nil {
			t.Fatalf("E-%d: %v", c.id, err)
		}
		r := got.Resolution
		if r.Delivery != c.want || r.Source != c.src || r.NeedsCleanBranch() != c.clean {
			t.Errorf("E-%d: %s from %s clean=%t, want %s from %s clean=%t",
				c.id, r.Delivery, r.Source, r.NeedsCleanBranch(), c.want, c.src, c.clean)
		}
	}
}

// TestAllowed checks a plan task against the type it becomes.
func TestAllowed(t *testing.T) {
	if ok, _ := taskdelivery.Allowed(tasktype.TaskTypeResearch, 0, delivery.PR); ok {
		t.Error("research allows pr")
	}
	if ok, _ := taskdelivery.Allowed(tasktype.TaskTypePlan, tasktype.TaskTypeBug, delivery.Upstream); !ok {
		t.Error("a plan becoming a bugfix refuses upstream")
	}
	if ok, _ := taskdelivery.Allowed(tasktype.TaskTypeEpic, 0, delivery.PR); ok {
		t.Error("epic allows pr")
	}
}
