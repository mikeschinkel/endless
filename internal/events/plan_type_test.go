package events_test

import (
	"database/sql"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/mikeschinkel/endless/internal/events"
	"github.com/mikeschinkel/endless/internal/kairos"
)

// planRows renders every task's type_id and becomes_type_id as
// "id type/becomes", NULL as "-".
func planRows(t *testing.T, db *sql.DB) string {
	t.Helper()
	rows, err := db.Query(`SELECT id, type_id, becomes_type_id FROM tasks ORDER BY id`)
	if err != nil {
		t.Fatalf("read types: %v", err)
	}
	defer rows.Close()
	var out []string
	for rows.Next() {
		var id int64
		var ty, b sql.NullInt64
		if err = rows.Scan(&id, &ty, &b); err != nil {
			t.Fatalf("scan types: %v", err)
		}
		out = append(out, fmt.Sprintf("%d %s/%s", id, nullInt(ty), nullInt(b)))
	}
	return strings.Join(out, "\n")
}

func kts(day string, n int) string {
	tm, err := time.Parse("2006-01-02", day)
	if err != nil {
		panic(err)
	}
	return kairos.New(tm.Add(time.Duration(n)*time.Second), 0, 1).String()
}

// TestPlanType_LiveAndRebuildAgree (E-2664) applies one ledger through the
// executor and the projector: a plan task filed with a proposed do type, one
// whose proposal is set then changed, and the approval's conversion, which
// writes type and clears becomes in one update.
func TestPlanType_LiveAndRebuildAgree(t *testing.T) {
	var ledger []events.Event
	n := 0
	next := func() string { n++; return kts("2026-11-20", n) }
	created := func(id int64, p events.TaskCreatedPayload) {
		p.Title, p.Phase, p.Status, p.Type = fmt.Sprintf("task %d", id), "now", "unplanned", "plan"
		p.Brief = "what is wanted"
		ledger = append(ledger, taskEvent(t, events.KindTaskCreated, id, next(), p))
	}
	fields := func(id int64, f map[string]any) {
		ledger = append(ledger, taskEvent(t, events.KindTaskFieldsUpdated, id, next(),
			events.TaskFieldsUpdatedPayload{Fields: f}))
	}

	created(900, events.TaskCreatedPayload{Becomes: strPtr("todo")})
	created(901, events.TaskCreatedPayload{})
	fields(901, map[string]any{"becomes": "bugfix"})
	created(902, events.TaskCreatedPayload{Becomes: strPtr("bugfix")})
	fields(902, map[string]any{"becomes": "todo"})
	fields(902, map[string]any{"type": "todo", "becomes": nil})

	liveDB := withExecutorDB(t)
	for i := range ledger {
		if _, err := events.Execute(&ledger[i], nil); err != nil {
			t.Fatalf("Execute %s on E-%s: %v", ledger[i].Kind, ledger[i].Entity.ID, err)
		}
	}

	dir := t.TempDir()
	w, err := events.NewWriter(dir, "c0de")
	if err != nil {
		t.Fatalf("NewWriter: %v", err)
	}
	for _, evt := range ledger {
		appendEvent(t, w, evt)
	}
	tempPath, result, err := events.ProjectToTempDB(dir)
	if err != nil {
		t.Fatalf("ProjectToTempDB: %v", err)
	}
	t.Cleanup(func() { os.Remove(tempPath) })
	if len(result.Errors) > 0 {
		t.Fatalf("projection reported errors: %v", result.Errors)
	}
	rebuiltDB, err := sql.Open("sqlite", tempPath)
	if err != nil {
		t.Fatalf("open projected db: %v", err)
	}
	defer rebuiltDB.Close()

	live, rebuilt := planRows(t, liveDB), planRows(t, rebuiltDB)
	want := "900 6/1\n901 6/2\n902 1/-"
	if live != want {
		t.Errorf("live rows:\n%s\nwant:\n%s", live, want)
	}
	if rebuilt != live {
		t.Errorf("live and rebuilt differ.\nlive:\n%s\nrebuilt:\n%s", live, rebuilt)
	}
	var brief string
	if err := liveDB.QueryRow(`SELECT content FROM task_content WHERE task_id = 900 AND name = 'brief'`).Scan(&brief); err != nil || brief != "what is wanted" {
		t.Errorf("brief = %q, %v; want the filed brief", brief, err)
	}
}

// TestPlanType_ExecutorRefuses pins the write-side guards on becomes: only a
// do type, and only on a plan task.
func TestPlanType_ExecutorRefuses(t *testing.T) {
	withExecutorDB(t)
	for i, c := range []struct{ typ, becomes string }{
		{"plan", "research"},
		{"plan", "brainstorm"},
		{"plan", "plan"},
		{"plan", "epic"},
		{"todo", "bugfix"},
	} {
		evt := taskEvent(t, events.KindTaskCreated, int64(920+i), kts("2026-11-20", i),
			events.TaskCreatedPayload{Title: "t", Phase: "now", Status: "unplanned",
				Type: c.typ, Becomes: strPtr(c.becomes)})
		if _, err := events.Execute(&evt, nil); err == nil {
			t.Errorf("a %s task becoming %s was accepted", c.typ, c.becomes)
		}
	}
}

// TestPlanType_LegacySlugStaysUntyped pins the replay rule: `plan` on an event
// older than E-2664 was never a type, so it still rebuilds as no type; on a
// newer event it is the plan type.
func TestPlanType_LegacySlugStaysUntyped(t *testing.T) {
	dir := t.TempDir()
	w, err := events.NewWriter(dir, "c0de")
	if err != nil {
		t.Fatalf("NewWriter: %v", err)
	}
	for _, c := range []struct {
		id  int64
		day string
	}{{930, "2026-04-01"}, {931, "2026-11-20"}} {
		appendEvent(t, w, taskEvent(t, events.KindTaskCreated, c.id, kts(c.day, 0),
			events.TaskCreatedPayload{Title: "t", Phase: "now", Status: "unplanned", Type: "plan"}))
	}
	tempPath, result, err := events.ProjectToTempDB(dir)
	if err != nil {
		t.Fatalf("ProjectToTempDB: %v", err)
	}
	t.Cleanup(func() { os.Remove(tempPath) })
	if len(result.Errors) > 0 {
		t.Fatalf("projection reported errors: %v", result.Errors)
	}
	db, err := sql.Open("sqlite", tempPath)
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	defer db.Close()
	if got, want := planRows(t, db), "930 -/-\n931 6/-"; got != want {
		t.Errorf("rows:\n%s\nwant:\n%s", got, want)
	}
}
