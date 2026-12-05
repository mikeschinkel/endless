package delivery_test

import (
	"database/sql"
	"strings"
	"testing"

	_ "modernc.org/sqlite"

	"github.com/mikeschinkel/endless/internal/delivery"
	"github.com/mikeschinkel/endless/internal/schema"
	"github.com/mikeschinkel/endless/internal/taskstatus"
)

// TestTable pins what each delivery declares (E-2787). A change here changes
// where work goes, so it should be deliberate.
func TestTable(t *testing.T) {
	type row struct {
		merges, submits, receiver bool
		settles                   string
	}
	want := map[delivery.Delivery]row{
		delivery.Land:     {true, false, false, "assumed"},
		delivery.PR:       {false, true, true, "merged"},
		delivery.Upstream: {false, true, false, "merged"},
		delivery.Outcome:  {false, false, false, "completed"},
	}
	if got := strings.Join(delivery.Slugs(), ","); got != "land,pr,upstream,outcome" {
		t.Errorf("Slugs() = %s", got)
	}
	for _, d := range delivery.All() {
		p := d.Props()
		got := row{p.MergesLocally, p.SubmitsExternally, p.ReceiverUsesEndless, p.SettlesAs}
		if got != want[d] {
			t.Errorf("%s = %+v, want %+v", d, got, want[d])
		}
		if !taskstatus.Valid(p.SettlesAs) || !taskstatus.Has(taskstatus.Terminal, p.SettlesAs) {
			t.Errorf("%s settles as %q, which is not a terminal status", d, p.SettlesAs)
		}
		if p.MergesLocally && p.SubmitsExternally {
			t.Errorf("%s both merges locally and submits externally", d)
		}
		if back, err := delivery.Parse(p.Slug); err != nil || back != d {
			t.Errorf("Parse(%q) = %v, %v", p.Slug, back, err)
		}
	}
	if _, err := delivery.Parse("ship"); err == nil {
		t.Error("Parse accepted an unknown slug")
	}
}

func ptr(b bool) *bool { return &b }

// TestResolve pins the inheritance rule: the task's own delivery, else the
// project default when the type allows it, else the type's default; and the
// project's receiver override over each delivery's own default.
func TestResolve(t *testing.T) {
	impl := []delivery.Delivery{delivery.Land, delivery.PR, delivery.Upstream}
	findings := []delivery.Delivery{delivery.Outcome}
	cases := []struct {
		name   string
		in     delivery.ResolveInput
		want   delivery.Delivery
		source delivery.Source
		clean  bool
	}{
		{"nothing set", delivery.ResolveInput{Allowed: impl, TypeDefault: delivery.Land}, delivery.Land, delivery.SourceType, false},
		{"task's own", delivery.ResolveInput{Task: delivery.PR, ProjectDefault: delivery.Upstream, Allowed: impl, TypeDefault: delivery.Land}, delivery.PR, delivery.SourceTask, false},
		{"project default", delivery.ResolveInput{ProjectDefault: delivery.Upstream, Allowed: impl, TypeDefault: delivery.Land}, delivery.Upstream, delivery.SourceProject, true},
		{"project default the type disallows", delivery.ResolveInput{ProjectDefault: delivery.Upstream, Allowed: findings, TypeDefault: delivery.Outcome}, delivery.Outcome, delivery.SourceType, false},
		{"pr to a team without Endless", delivery.ResolveInput{Task: delivery.PR, ProjectReceiverUsesEndless: ptr(false), Allowed: impl, TypeDefault: delivery.Land}, delivery.PR, delivery.SourceTask, true},
		{"upstream that uses Endless", delivery.ResolveInput{Task: delivery.Upstream, ProjectReceiverUsesEndless: ptr(true), Allowed: impl, TypeDefault: delivery.Land}, delivery.Upstream, delivery.SourceTask, false},
		{"land never needs a clean branch", delivery.ResolveInput{ProjectReceiverUsesEndless: ptr(false), Allowed: impl, TypeDefault: delivery.Land}, delivery.Land, delivery.SourceType, false},
	}
	for _, c := range cases {
		r := delivery.Resolve(c.in)
		if r.Delivery != c.want || r.Source != c.source || r.NeedsCleanBranch() != c.clean {
			t.Errorf("%s: got %s from %s, clean=%t; want %s from %s, clean=%t",
				c.name, r.Delivery, r.Source, r.NeedsCleanBranch(), c.want, c.source, c.clean)
		}
	}
}

func newSeededDB(t *testing.T) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite", ":memory:")
	if err != nil {
		t.Fatalf("open db: %v", err)
	}
	db.SetMaxOpenConns(1)
	t.Cleanup(func() { db.Close() })
	if err := schema.Migrate(db); err != nil {
		t.Fatalf("migrate: %v", err)
	}
	return db
}

func TestVerifyIntegrity_Seeded(t *testing.T) {
	if err := delivery.VerifyIntegrity(newSeededDB(t)); err != nil {
		t.Fatalf("seeded deliveries drift from the enum: %v", err)
	}
}

// TestVerifyIntegrity_Drift fails closed on every mirrored column, a missing
// row and an extra one.
func TestVerifyIntegrity_Drift(t *testing.T) {
	for _, prop := range delivery.Registry {
		t.Run(prop.Name, func(t *testing.T) {
			db := newSeededDB(t)
			set := prop.Name + ` = 'drifted'`
			if prop.Bool {
				set = prop.Name + ` = 1 - ` + prop.Name
			}
			if _, err := db.Exec(`UPDATE deliveries SET ` + set + ` WHERE slug = 'pr'`); err != nil {
				t.Fatal(err)
			}
			if err := delivery.VerifyIntegrity(db); err == nil || !strings.Contains(err.Error(), prop.Name+" mismatch") {
				t.Errorf("expected %s mismatch, got %v", prop.Name, err)
			}
		})
	}
	db := newSeededDB(t)
	if _, err := db.Exec(`INSERT INTO deliveries (id, slug, label) VALUES (99, 'rogue', 'Rogue')`); err != nil {
		t.Fatal(err)
	}
	if err := delivery.VerifyIntegrity(db); err == nil || !strings.Contains(err.Error(), "no matching enum constant") {
		t.Errorf("expected unknown-row error, got %v", err)
	}
	db = newSeededDB(t)
	if _, err := db.Exec(`DELETE FROM deliveries WHERE slug = 'upstream'`); err != nil {
		t.Fatal(err)
	}
	if err := delivery.VerifyIntegrity(db); err == nil || !strings.Contains(err.Error(), "missing") {
		t.Errorf("expected missing-row error, got %v", err)
	}
}
