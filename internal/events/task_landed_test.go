package events

import (
	"database/sql"
	"encoding/json"
	"path/filepath"
	"strconv"
	"testing"
	"time"

	"github.com/mikeschinkel/endless/internal/kairos"
	"github.com/mikeschinkel/endless/internal/schema"
	_ "modernc.org/sqlite"
)

// kairosTS encodes t as the 15-char kairos string production always carries in
// evt.TS. execTaskLanded derives landed_at from it, so tests must use a real
// kairos value rather than a plain ISO string.
func kairosTS(t time.Time) string {
	return kairos.New(t, 0, 0x1337).String()
}

func newLandingTestDB(t *testing.T) *sql.DB {
	t.Helper()
	path := filepath.Join(t.TempDir(), "test.db")
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatalf("open: %v", err)
	}
	t.Cleanup(func() { db.Close() })
	db.SetMaxOpenConns(1)
	if err := schema.Migrate(db); err != nil {
		t.Fatalf("apply schema: %v", err)
	}
	if _, err := db.Exec(`PRAGMA foreign_keys=ON`); err != nil {
		t.Fatalf("set fks: %v", err)
	}
	if _, err := db.Exec(
		`INSERT INTO projects (id, name, path, status, created_at, updated_at)
		 VALUES (1, 'test', '/tmp/test', 'active', '2026-05-16T00:00:00', '2026-05-16T00:00:00')`,
	); err != nil {
		t.Fatalf("seed project: %v", err)
	}
	if _, err := db.Exec(
		`INSERT INTO tasks (id, project_id, title, phase, status, type_id)
		 VALUES (1337, 1, 'probe', 'now', 'underway', 1)`,
	); err != nil {
		t.Fatalf("seed task: %v", err)
	}
	return db
}

func landedEvent(t *testing.T, taskID int64, sessionID string) *Event {
	t.Helper()
	payload, err := json.Marshal(TaskLandedPayload{
		MergeCommitSHA: "deadbeef",
	})
	if err != nil {
		t.Fatalf("marshal payload: %v", err)
	}
	return &Event{
		V:       1,
		TS:      kairosTS(time.Date(2026, 5, 20, 12, 0, 0, 0, time.UTC)),
		Kind:    KindTaskLanded,
		Project: "test",
		Entity:  EntityRef{Type: EntityTask, ID: strconv.FormatInt(taskID, 10)},
		Actor: Actor{
			Kind:      ActorCLI,
			ID:        "user@host",
			SessionID: sessionID,
		},
		Payload: payload,
	}
}

func TestExecTaskLanded_InsertsRow(t *testing.T) {
	db := newLandingTestDB(t)
	evt := landedEvent(t, 1337, "")

	if _, err := execTaskLanded(db, evt); err != nil {
		t.Fatalf("execTaskLanded: %v", err)
	}

	var (
		taskID        int64
		sessionID     sql.NullInt64
		sha, landedAt string
	)
	err := db.QueryRow(
		`SELECT task_id, session_id, merge_commit_sha, landed_at
		 FROM task_landings WHERE task_id = ?`,
		1337,
	).Scan(&taskID, &sessionID, &sha, &landedAt)
	if err != nil {
		t.Fatalf("query: %v", err)
	}
	if taskID != 1337 {
		t.Errorf("task_id: got %d, want 1337", taskID)
	}
	if sessionID.Valid {
		t.Errorf("expected NULL session_id when actor has empty SessionID, got %d", sessionID.Int64)
	}
	if sha != "deadbeef" {
		t.Errorf("merge_commit_sha: got %q", sha)
	}
	// landed_at is derived from evt.TS (not now()), so it equals the event's
	// physical instant to the second.
	if want := "2026-05-20T12:00:00"; landedAt != want {
		t.Errorf("landed_at: got %q, want %q", landedAt, want)
	}
}

// TestExecTaskLanded_LegacyBranchKeyIgnored is the compatibility claim E-2108
// leaves behind: every task.landed already in the ledger carries a "branch" key
// that TaskLandedPayload no longer declares, and the column it fed is gone. The
// event must still execute — a rebuild replays the whole ledger — so the key has
// to be dropped silently rather than rejected or written somewhere.
func TestExecTaskLanded_LegacyBranchKeyIgnored(t *testing.T) {
	db := newLandingTestDB(t)
	evt := landedEvent(t, 1337, "")
	evt.Payload = json.RawMessage(
		`{"branch":"task/1337-stop-deleting-worktrees","merge_commit_sha":"6671bca9"}`,
	)

	if _, err := execTaskLanded(db, evt); err != nil {
		t.Fatalf("execTaskLanded on a pre-E-2108 payload: %v", err)
	}

	var sha string
	if err := db.QueryRow(
		"SELECT merge_commit_sha FROM task_landings WHERE task_id = ?", 1337,
	).Scan(&sha); err != nil {
		t.Fatalf("query: %v", err)
	}
	if sha != "6671bca9" {
		t.Errorf("merge_commit_sha: got %q, want %q", sha, "6671bca9")
	}
}

// TestExecTaskLanded_HistoricalTSSetsLandedAt is the E-1719 backfill core: a
// task.landed stamped with a historical --ts (here 2026-05-09) records that
// date as landed_at, so a backfilled row reflects when the work really landed.
func TestExecTaskLanded_HistoricalTSSetsLandedAt(t *testing.T) {
	db := newLandingTestDB(t)
	evt := landedEvent(t, 1337, "")
	evt.TS = kairosTS(time.Date(2026, 5, 9, 18, 30, 0, 0, time.UTC))
	payload, _ := json.Marshal(TaskLandedPayload{MergeCommitSHA: "6671bca9"})
	evt.Payload = payload

	if _, err := execTaskLanded(db, evt); err != nil {
		t.Fatalf("execTaskLanded: %v", err)
	}

	var landedAt string
	if err := db.QueryRow(
		"SELECT landed_at FROM task_landings WHERE task_id = ?", 1337,
	).Scan(&landedAt); err != nil {
		t.Fatalf("query: %v", err)
	}
	if want := "2026-05-09T18:30:00"; landedAt != want {
		t.Errorf("landed_at: got %q, want %q (the historical --ts, not now())", landedAt, want)
	}
}

func TestExecTaskLanded_PreservesSessionID(t *testing.T) {
	db := newLandingTestDB(t)
	// Seed the session row so the FK on task_landings.session_id holds.
	if _, err := db.Exec(
		`INSERT INTO sessions (id, session_id, project_id, started_at)
		 VALUES (42, 'sess-42', 1, '2026-05-20T11:00:00')`,
	); err != nil {
		t.Fatalf("seed session: %v", err)
	}

	evt := landedEvent(t, 1337, "42")
	if _, err := execTaskLanded(db, evt); err != nil {
		t.Fatalf("execTaskLanded: %v", err)
	}

	var sessionID sql.NullInt64
	if err := db.QueryRow(
		"SELECT session_id FROM task_landings WHERE task_id = ?",
		1337,
	).Scan(&sessionID); err != nil {
		t.Fatalf("query: %v", err)
	}
	if !sessionID.Valid {
		t.Errorf("expected non-NULL session_id when actor.session_id is set")
	}
	if sessionID.Int64 != 42 {
		t.Errorf("session_id: got %d, want 42", sessionID.Int64)
	}
}

func TestExecTaskLanded_AppendsOnReland(t *testing.T) {
	db := newLandingTestDB(t)

	// First land
	first := landedEvent(t, 1337, "")
	if _, err := execTaskLanded(db, first); err != nil {
		t.Fatalf("first execTaskLanded: %v", err)
	}

	// Second land (re-land after a follow-up commit)
	second := landedEvent(t, 1337, "")
	secondPayload, _ := json.Marshal(TaskLandedPayload{
		MergeCommitSHA: "feedface",
	})
	second.Payload = secondPayload
	second.TS = kairosTS(time.Date(2026, 5, 20, 13, 0, 0, 0, time.UTC))
	if _, err := execTaskLanded(db, second); err != nil {
		t.Fatalf("second execTaskLanded: %v", err)
	}

	var count int
	if err := db.QueryRow(
		"SELECT COUNT(*) FROM task_landings WHERE task_id = ?",
		1337,
	).Scan(&count); err != nil {
		t.Fatalf("count: %v", err)
	}
	if count != 2 {
		t.Errorf("expected 2 landing rows after re-land, got %d", count)
	}
}

func TestTaskLandedKind_IsValid(t *testing.T) {
	if !ValidKinds[KindTaskLanded] {
		t.Fatalf("KindTaskLanded missing from ValidKinds map")
	}
}

// TestLandReopenLandAgain pins E-2713's relanding: a landed task reopened for
// post-land code (`landed → underway`, carrying the user's approval and the
// changed files) lands a second time, and the second land appends a
// task_landings row while the first stays as it was.
func TestLandReopenLandAgain(t *testing.T) {
	db := newLandingTestDB(t)
	status := func(from, to string, extra map[string]any) {
		t.Helper()
		p := map[string]any{"old_status": from, "new_status": to}
		for k, v := range extra {
			p[k] = v
		}
		raw, err := json.Marshal(p)
		if err != nil {
			t.Fatal(err)
		}
		evt := landedEvent(t, 1337, "")
		evt.Kind, evt.Payload = KindTaskStatusChanged, raw
		if _, err := execTaskStatusChanged(db, evt, nil); err != nil {
			t.Fatalf("%s → %s: %v", from, to, err)
		}
	}
	if _, err := execTaskLanded(db, landedEvent(t, 1337, "")); err != nil {
		t.Fatalf("first land: %v", err)
	}
	status("underway", "landed", nil)
	var first string
	if err := db.QueryRow(`SELECT merge_commit_sha || '@' || landed_at FROM task_landings WHERE task_id = 1337`).Scan(&first); err != nil {
		t.Fatal(err)
	}

	status("landed", "underway", map[string]any{"approved_by": "user", "changed_files": []string{"src/x.py"}})

	second := landedEvent(t, 1337, "")
	second.Payload = json.RawMessage(`{"merge_commit_sha":"cafef00d"}`)
	second.TS = kairosTS(time.Date(2026, 5, 21, 12, 0, 0, 0, time.UTC))
	if _, err := execTaskLanded(db, second); err != nil {
		t.Fatalf("second land: %v", err)
	}
	rows, err := db.Query(`SELECT merge_commit_sha || '@' || landed_at FROM task_landings WHERE task_id = 1337 ORDER BY landed_at`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	var got []string
	for rows.Next() {
		var s string
		if err := rows.Scan(&s); err != nil {
			t.Fatal(err)
		}
		got = append(got, s)
	}
	if len(got) != 2 || got[0] != first || got[1] != "cafef00d@2026-05-21T12:00:00" {
		t.Errorf("landings = %v; want the first (%s) kept and the second appended", got, first)
	}
}
