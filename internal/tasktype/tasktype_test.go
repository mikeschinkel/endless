package tasktype_test

import (
	"database/sql"
	"github.com/mikeschinkel/endless/internal/delivery"
	"strings"
	"testing"

	_ "modernc.org/sqlite"

	"github.com/mikeschinkel/endless/internal/schema"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

func TestParse_AcceptsKnownSlugs(t *testing.T) {
	cases := map[string]tasktype.TaskType{
		"todo":       tasktype.TaskTypeTask,
		"bugfix":     tasktype.TaskTypeBug,
		"research":   tasktype.TaskTypeResearch,
		"epic":       tasktype.TaskTypeEpic,
		"brainstorm": tasktype.TaskTypeBrainstorm,
		"plan":       tasktype.TaskTypePlan,
		"release":    tasktype.TaskTypeRelease,
	}
	for slug, want := range cases {
		got, err := tasktype.Parse(slug)
		if err != nil {
			t.Errorf("Parse(%q) returned error: %v", slug, err)
			continue
		}
		if got != want {
			t.Errorf("Parse(%q) = %d, want %d", slug, got, want)
		}
	}
}

// E-1659: 'task'->'todo' and 'bug'->'bugfix' renamed the slugs, but the legacy
// slugs must still Parse to the same ids so historical task.created /
// task.fields_updated events replay correctly (the type_id is stable; only the
// label moved). String() emits only the current slugs — see StringRoundTrip.
func TestParse_AcceptsLegacyAliases(t *testing.T) {
	cases := map[string]tasktype.TaskType{
		"task": tasktype.TaskTypeTask,
		"bug":  tasktype.TaskTypeBug,
	}
	for slug, want := range cases {
		got, err := tasktype.Parse(slug)
		if err != nil {
			t.Errorf("Parse(%q) legacy alias returned error: %v", slug, err)
			continue
		}
		if got != want {
			t.Errorf("Parse(%q) = %d, want %d", slug, got, want)
		}
	}
}

func TestParse_RejectsUnknown(t *testing.T) {
	for _, slug := range []string{"", "chore", "spike", "decision", "TODO", "Todo"} {
		_, err := tasktype.Parse(slug)
		if err == nil {
			t.Errorf("Parse(%q) accepted invalid value", slug)
			continue
		}
		if !strings.Contains(err.Error(), "invalid task type") {
			t.Errorf("Parse(%q) error did not mention 'invalid task type': %v", slug, err)
		}
	}
}

func TestTaskType_StringRoundTrip(t *testing.T) {
	for _, tt := range tasktype.All() {
		slug := tt.String()
		parsed, err := tasktype.Parse(slug)
		if err != nil {
			t.Errorf("round-trip failed for %v: Parse(%q) → %v", tt, slug, err)
			continue
		}
		if parsed != tt {
			t.Errorf("round-trip mismatch: %v.String()=%q, Parse(%q)=%v", tt, slug, slug, parsed)
		}
	}
}

func TestAll_HasExpectedCount(t *testing.T) {
	all := tasktype.All()
	if len(all) != 7 {
		t.Errorf("All() returned %d, want 7", len(all))
	}
}

// newSeededDB builds a database from the real migrations and seeds, so the
// tests below exercise the task_types table exactly as a connect leaves it.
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

func mustExec(t *testing.T, db *sql.DB, q string) {
	t.Helper()
	if _, err := db.Exec(q); err != nil {
		t.Fatalf("%s: %v", q, err)
	}
}

// TestVerifyIntegrity_OK is the seed half of the drift gate: the values
// seeds.sql writes match the Go table for every type and every property.
func TestVerifyIntegrity_OK(t *testing.T) {
	db := newSeededDB(t)
	if err := tasktype.VerifyIntegrity(db); err != nil {
		t.Errorf("VerifyIntegrity returned error on the seeded table: %v", err)
	}
}

func TestVerifyIntegrity_MissingEnumRow(t *testing.T) {
	db := newSeededDB(t)
	mustExec(t, db, `PRAGMA foreign_keys = OFF`)
	mustExec(t, db, `DELETE FROM task_types WHERE id = 7`)
	err := tasktype.VerifyIntegrity(db)
	if err == nil || !strings.Contains(err.Error(), "missing from task_types") {
		t.Errorf("expected missing-row error, got %v", err)
	}
}

func TestVerifyIntegrity_SlugMismatch(t *testing.T) {
	db := newSeededDB(t)
	mustExec(t, db, `UPDATE task_types SET slug = 'tsk' WHERE id = 1`)
	err := tasktype.VerifyIntegrity(db)
	if err == nil || !strings.Contains(err.Error(), "slug mismatch") {
		t.Errorf("expected slug-mismatch error, got %v", err)
	}
}

func TestVerifyIntegrity_LabelMismatch(t *testing.T) {
	db := newSeededDB(t)
	mustExec(t, db, `UPDATE task_types SET label = 'Wrong' WHERE id = 1`)
	err := tasktype.VerifyIntegrity(db)
	if err == nil || !strings.Contains(err.Error(), "label mismatch") {
		t.Errorf("expected label-mismatch error, got %v", err)
	}
}

func TestVerifyIntegrity_UnknownTableRow(t *testing.T) {
	db := newSeededDB(t)
	mustExec(t, db, `INSERT INTO task_types (id, slug, label) VALUES (99, 'rogue', 'Rogue')`)
	err := tasktype.VerifyIntegrity(db)
	if err == nil || !strings.Contains(err.Error(), "no matching enum constant") {
		t.Errorf("expected unknown-row error, got %v", err)
	}
}

// TestVerifyIntegrity_PropertyMismatch is the drift gate for every mirrored
// property: changing any one column on one row fails closed and names it.
func TestVerifyIntegrity_PropertyMismatch(t *testing.T) {
	for _, prop := range tasktype.Registry {
		t.Run(prop.Name, func(t *testing.T) {
			db := newSeededDB(t)
			set := prop.Name + ` = 'drifted'`
			if prop.Bool {
				set = prop.Name + ` = 1 - ` + prop.Name
			}
			mustExec(t, db, `UPDATE task_types SET `+set+` WHERE slug = 'todo'`)
			err := tasktype.VerifyIntegrity(db)
			if err == nil || !strings.Contains(err.Error(), prop.Name+" mismatch") {
				t.Errorf("expected %s-mismatch error, got %v", prop.Name, err)
			}
		})
	}
}

// TestAutoSpawnable pins which types the auto-spawn job may start (E-1814):
// implementation work only.
func TestAutoSpawnable(t *testing.T) {
	want := map[tasktype.TaskType]bool{
		tasktype.TaskTypeTask:       true,
		tasktype.TaskTypeBug:        true,
		tasktype.TaskTypeResearch:   false,
		tasktype.TaskTypeEpic:       false,
		tasktype.TaskTypeBrainstorm: false,
		tasktype.TaskTypePlan:       false,
		tasktype.TaskTypeRelease:    false,
	}
	for _, tt := range tasktype.All() {
		if got := tt.AutoSpawnable(); got != want[tt] {
			t.Errorf("%s.AutoSpawnable() = %t, want %t", tt, got, want[tt])
		}
	}
}

// TestLandProperties pins how `worktree land` treats each type (E-2262): the
// implementation types need a user verify and settle on land; the findings
// types never land; an epic lands ungated and unsettled.
func TestLandProperties(t *testing.T) {
	type props struct{ lands, requires, settles bool }
	want := map[tasktype.TaskType]props{
		tasktype.TaskTypeTask:       {true, true, true},
		tasktype.TaskTypeBug:        {true, true, true},
		tasktype.TaskTypeResearch:   {false, false, false},
		tasktype.TaskTypeEpic:       {true, false, false},
		tasktype.TaskTypeBrainstorm: {false, false, false},
		tasktype.TaskTypePlan:       {false, false, false},
		// E-2687: a release lands and settles, but needs no verify suite.
		tasktype.TaskTypeRelease: {true, false, true},
	}
	for _, tt := range tasktype.All() {
		got := props{tt.Lands(), tt.RequiresVerifySuite(), tt.SettlesOnLand()}
		if got != want[tt] {
			t.Errorf("%s land properties = %+v, want %+v", tt, got, want[tt])
		}
	}
}

// TestPlanTarget pins what a plan task may become (E-2664): the do types only.
func TestPlanTarget(t *testing.T) {
	want := map[tasktype.TaskType]bool{
		tasktype.TaskTypeTask:       true,
		tasktype.TaskTypeBug:        true,
		tasktype.TaskTypeResearch:   false,
		tasktype.TaskTypeEpic:       false,
		tasktype.TaskTypeBrainstorm: false,
		tasktype.TaskTypePlan:       false,
	}
	for _, tt := range tasktype.All() {
		if got := tt.PlanTarget(); got != want[tt] {
			t.Errorf("%s.PlanTarget() = %t, want %t", tt, got, want[tt])
		}
	}
	if got := strings.Join(tasktype.PlanTargets(), ","); got != "todo,bugfix" {
		t.Errorf("PlanTargets() = %s, want todo,bugfix", got)
	}
}

// TestLetter_NonEmptyAndDistinct pins E-2710: every type draws its own letter in
// the type column, so a new type cannot fall back to another type's letter.
func TestLetter_NonEmptyAndDistinct(t *testing.T) {
	seen := make(map[string]tasktype.TaskType)
	for _, tt := range tasktype.All() {
		l := tt.Letter()
		if l == "" {
			t.Errorf("%s has an empty Letter()", tt)
			continue
		}
		if other, dup := seen[l]; dup {
			t.Errorf("%s and %s share Letter() %q", other, tt, l)
		}
		seen[l] = tt
	}
}

// TestPropertiesTable pins the six declared lifecycle properties and the
// derived lane for every type (E-2323). A change here is a change in how a
// type behaves, so it should be deliberate.
func TestPropertiesTable(t *testing.T) {
	type row struct {
		deliverable tasktype.Deliverable
		interaction tasktype.Interaction
		done        tasktype.DoneSignal
		accept      tasktype.Acceptance
		lane        tasktype.Lane
	}
	want := map[tasktype.TaskType]row{
		tasktype.TaskTypeTask:       {"landed", "plan-driven", "unverified", "confirmed-or-assumed", "verification"},
		tasktype.TaskTypeBug:        {"landed", "plan-driven", "unverified", "confirmed-or-assumed", "verification"},
		tasktype.TaskTypeRelease:    {"landed", "plan-driven", "unverified", "confirmed-or-assumed", "verification"},
		tasktype.TaskTypeEpic:       {"descendants", "collaborative", "none", "completed", "completion"},
		tasktype.TaskTypeResearch:   {"outcome", "collaborative", "unreviewed", "completed", "review"},
		tasktype.TaskTypeBrainstorm: {"outcome", "collaborative", "unreviewed", "completed", "review"},
		tasktype.TaskTypePlan:       {"none", "collaborative", "none", "none", "none"},
	}
	for _, tt := range tasktype.All() {
		p := tt.Props()
		got := row{p.Deliverable, p.Interaction, p.DoneSignal, p.Acceptance, p.Lane()}
		if got != want[tt] {
			t.Errorf("%s properties = %+v, want %+v", tt, got, want[tt])
		}
		if p.Isolation != tasktype.IsolationProjectWorktree {
			t.Errorf("%s isolation = %q, want project-worktree", tt, p.Isolation)
		}
	}
}

// TestDeliveriesTable pins which deliveries each type allows and its default
// (E-2787). Delivery replaced Retention: how finished work leaves Endless is
// the task's delivery, and the type only bounds it.
func TestDeliveriesTable(t *testing.T) {
	want := map[tasktype.TaskType][2]string{
		tasktype.TaskTypeTask:       {"land,pr,upstream", "land"},
		tasktype.TaskTypeBug:        {"land,pr,upstream", "land"},
		tasktype.TaskTypePlan:       {"land,pr,upstream", "land"},
		tasktype.TaskTypeEpic:       {"land", "land"},
		tasktype.TaskTypeRelease:    {"land", "land"},
		tasktype.TaskTypeResearch:   {"outcome", "outcome"},
		tasktype.TaskTypeBrainstorm: {"outcome", "outcome"},
	}
	for _, tt := range tasktype.All() {
		p := tt.Props()
		got := [2]string{delivery.Join(p.Deliveries), p.DefaultDelivery.String()}
		if got != want[tt] {
			t.Errorf("%s deliveries = %v, want %v", tt, got, want[tt])
		}
		if !p.AllowsDelivery(p.DefaultDelivery) {
			t.Errorf("%s does not allow its own default %s", tt, p.DefaultDelivery)
		}
	}
}

// TestPlanDeliveriesAreItsTargets: a plan task's delivery is the delivery of
// the task it becomes, so the plan type allows exactly the union of its plan
// targets' sets, and nothing more.
func TestPlanDeliveriesAreItsTargets(t *testing.T) {
	union := map[delivery.Delivery]bool{}
	for _, tt := range tasktype.All() {
		if tt.PlanTarget() {
			for _, d := range tt.Props().Deliveries {
				union[d] = true
			}
		}
	}
	for _, tt := range tasktype.All() {
		p := tt.Props()
		if !p.ConvertsOnApproval {
			continue
		}
		if len(p.Deliveries) != len(union) {
			t.Errorf("%s allows %s, want the union of its targets' sets", tt, delivery.Join(p.Deliveries))
		}
		for _, d := range p.Deliveries {
			if !union[d] {
				t.Errorf("%s allows %s, which no plan target allows", tt, d)
			}
		}
	}
}

// TestEveryPropertyHasAValue fails when a type leaves a text property empty:
// an empty value would answer "no" to every question about it silently.
func TestEveryPropertyHasAValue(t *testing.T) {
	for _, tt := range tasktype.All() {
		for _, prop := range tasktype.Registry {
			if prop.Value(tt.Props()) == "" {
				t.Errorf("%s declares no value for %s", tt, prop.Name)
			}
		}
	}
}

// TestPropsOf_Unknown pins the zero answer for an untyped or unknown slug.
func TestPropsOf_Unknown(t *testing.T) {
	for _, slug := range []string{"", "rogue"} {
		p := tasktype.PropsOf(slug)
		if p.Deliverable != "" || p.Lands() || p.Lane() != tasktype.LaneNone {
			t.Errorf("PropsOf(%q) = %+v, want the zero Properties", slug, p)
		}
	}
	if tasktype.PropsOf("bug").Slug != "bugfix" {
		t.Errorf("PropsOf resolves the legacy alias bug")
	}
}
