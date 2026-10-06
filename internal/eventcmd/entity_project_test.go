package eventcmd

import (
	"bytes"
	"database/sql"
	"os/exec"
	"path/filepath"
	"testing"

	"github.com/mikeschinkel/endless/internal/events"
)

// E-2216: an event about an existing entity takes its project — and its ledger
// and repo — from the entity, never from the caller's cwd. Observed: `task
// update E-1629` run from the endless checkout stamped a go-tealeaves task's
// change "endless" and committed it into endless' ledger.

// twoProjectFixture builds two git-initialised project roots registered as
// "alpha" and "beta", with task 7 in beta and decision 3 in beta. It returns
// the config dir and both roots.
func twoProjectFixture(t *testing.T) (cfgDir, alphaRoot, betaRoot string) {
	t.Helper()
	cfgDir = t.TempDir()
	alphaRoot = resolvedTempDir(t)
	betaRoot = resolvedTempDir(t)
	gitInit(t, alphaRoot)
	gitInit(t, betaRoot)
	dbPath := initSchemaDB(t, cfgDir)

	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatalf("open db: %v", err)
	}
	defer db.Close()
	for _, stmt := range []string{
		"INSERT INTO projects (id, name, path) VALUES (1, 'alpha', '" + alphaRoot + "')",
		"INSERT INTO projects (id, name, path) VALUES (2, 'beta', '" + betaRoot + "')",
		`INSERT INTO tasks (id, project_id, title, phase, status, type_id, sort_order)
		 VALUES (7, 2, 'beta task', 'now', 'ready', 1, 10)`,
		"INSERT INTO decisions (id, project_id, title) VALUES (3, 2, 'beta decision')",
	} {
		if _, err := db.Exec(stmt); err != nil {
			t.Fatalf("seed %q: %v", stmt, err)
		}
	}
	return cfgDir, alphaRoot, betaRoot
}

// resolvedTempDir returns a symlink-resolved temp dir: on macOS t.TempDir()
// sits under /var, a symlink to /private/var, and project paths are stored
// resolved.
func resolvedTempDir(t *testing.T) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatalf("resolve temp dir: %v", err)
	}
	return dir
}

// emitAs runs `event emit` the way the Python CLI does today: --project and
// --project-root name the CALLER's project (alpha), not the entity's.
func emitAs(t *testing.T, cfgDir, callerRoot, kind, entityType, entityID, payload string) ([]byte, error) {
	t.Helper()
	return exec.Command(endlessGoBin(t), "--db-dir", cfgDir,
		"event", "emit",
		"--kind", kind,
		"--project", "alpha",
		"--entity-type", entityType,
		"--entity-id", entityID,
		"--actor-kind", "cli",
		"--actor-id", "test",
		"--node-id", "a7f3",
		"--project-root", callerRoot,
		"--payload", payload,
	).CombinedOutput()
}

func ledgerEvents(t *testing.T, root string) []events.Event {
	t.Helper()
	evts, err := events.ReadAllEvents(root)
	if err != nil {
		t.Fatalf("read ledger at %s: %v", root, err)
	}
	return evts
}

func TestEventEmit_ExistingEntityTakesItsOwnProject(t *testing.T) {
	cases := []struct {
		name, kind, entityType, entityID, payload string
	}{
		{"task update", "task.fields_updated", "task", "7", `{"fields":{"phase":"later"}}`},
		{"decision update", "decision.fields_updated", "decision", "3", `{"fields":{"title":"renamed"}}`},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cfgDir, alphaRoot, betaRoot := twoProjectFixture(t)

			out, err := emitAs(t, cfgDir, alphaRoot, c.kind, c.entityType, c.entityID, c.payload)
			if err != nil {
				t.Fatalf("emit: %v\n%s", err, out)
			}

			if evts := ledgerEvents(t, alphaRoot); len(evts) != 0 {
				t.Errorf("caller's ledger (alpha) holds %d events, want 0: %+v", len(evts), evts)
			}
			evts := ledgerEvents(t, betaRoot)
			if len(evts) != 1 {
				t.Fatalf("entity's ledger (beta) holds %d events, want 1", len(evts))
			}
			if evts[0].Project != "beta" {
				t.Errorf("event stamped project %q, want %q", evts[0].Project, "beta")
			}
			if dirty := gitStatus(t, betaRoot); dirty != "" {
				t.Errorf("beta ledger not committed in beta's repo:\n%s", dirty)
			}
		})
	}
}

func gitStatus(t *testing.T, dir string) string {
	t.Helper()
	out, err := exec.Command("git", "-C", dir, "status", "--porcelain").CombinedOutput()
	if err != nil {
		t.Fatalf("git status: %v\n%s", err, out)
	}
	return string(out)
}

// A question belongs to its task's project, both when it is asked (entity: the
// task) and when it is resolved (entity: the question).
func TestEventEmit_QuestionEventsTakeTheirTasksProject(t *testing.T) {
	cfgDir, alphaRoot, betaRoot := twoProjectFixture(t)

	out, err := emitAs(t, cfgDir, alphaRoot, "task.questions_asked", "task", "7",
		`{"questions":[{"question":"q?"}]}`)
	if err != nil {
		t.Fatalf("ask: %v\n%s", err, out)
	}
	out, err = emitAs(t, cfgDir, alphaRoot, "task_question.resolved", "task_question", "1",
		`{"status":"withdrawn","reason":"moot"}`)
	if err != nil {
		t.Fatalf("resolve: %v\n%s", err, out)
	}

	if evts := ledgerEvents(t, alphaRoot); len(evts) != 0 {
		t.Errorf("caller's ledger (alpha) holds %d events, want 0", len(evts))
	}
	evts := ledgerEvents(t, betaRoot)
	if len(evts) != 2 {
		t.Fatalf("task's ledger (beta) holds %d events, want 2", len(evts))
	}
	for _, e := range evts {
		if e.Project != "beta" {
			t.Errorf("%s stamped project %q, want %q", e.Kind, e.Project, "beta")
		}
	}
}

// An id with no row has no project to record its event in: refused before
// anything is written anywhere.
func TestEventEmit_MissingEntityIsRefused(t *testing.T) {
	cfgDir, alphaRoot, betaRoot := twoProjectFixture(t)

	out, err := emitAs(t, cfgDir, alphaRoot, "task.fields_updated", "task", "999",
		`{"fields":{"phase":"later"}}`)
	if err == nil {
		t.Fatalf("emit about a missing task succeeded:\n%s", out)
	}
	if !bytes.Contains(out, []byte("no task 999")) {
		t.Errorf("refusal = %s, want it to name the missing task", out)
	}
	for _, root := range []string{alphaRoot, betaRoot} {
		if evts := ledgerEvents(t, root); len(evts) != 0 {
			t.Errorf("refusal still wrote %d events to %s", len(evts), root)
		}
	}
}

// A create has no entity yet, so the caller's --project decides.
func TestEventEmit_CreateKeepsCallersProject(t *testing.T) {
	cfgDir, alphaRoot, betaRoot := twoProjectFixture(t)

	out, err := emitAs(t, cfgDir, alphaRoot, "task.created", "task", "",
		`{"title":"new","phase":"now","status":"unplanned","type":"todo"}`)
	if err != nil {
		t.Fatalf("create: %v\n%s", err, out)
	}
	evts := ledgerEvents(t, alphaRoot)
	if len(evts) != 1 || evts[0].Project != "alpha" {
		t.Errorf("alpha's ledger = %+v, want one task.created stamped alpha", evts)
	}
	if evts := ledgerEvents(t, betaRoot); len(evts) != 0 {
		t.Errorf("beta's ledger holds %d events, want 0", len(evts))
	}
}
