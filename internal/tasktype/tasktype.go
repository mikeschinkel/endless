// Package tasktype defines the TaskType Go enum, the source of truth for
// tasks.type_id (per ED-1506: const-in-code is the source of truth, the
// task_types SQL table mirrors it), and the one table of properties each type
// declares (E-2323). The package lives outside internal/events and
// internal/monitor so both can depend on it without a cycle.
//
// ED-1623: code branches on what a type declares, never on which type it is.
// Ask whether a task's deliverable is landed, not whether it is a todo or a
// bugfix. Every behavioral fact about a type is a field of Properties, written
// once in the types table below; nothing outside this package compares against
// a type's constant or slug except to identify or default one
// (TestNoTypeNameBranches guards it).
//
// Adding a type = add an enum constant and its row in types below + add a seed
// row in internal/schema/seeds.sql and schema.sql. Adding a property = add a
// field, its value in every row, an entry in Registry, and a task_types column
// (a migration plus both seed files). The VerifyIntegrity startup check fails
// closed on drift either way.
package tasktype

import (
	"database/sql"
	"fmt"
	"strings"

	"github.com/mikeschinkel/endless/internal/delivery"
)

// TaskType is the closed enumeration of task type values.
type TaskType int

const (
	TaskTypeTask       TaskType = 1
	TaskTypeBug        TaskType = 2
	TaskTypeResearch   TaskType = 3
	TaskTypeEpic       TaskType = 4
	TaskTypeBrainstorm TaskType = 5
	// TaskTypePlan (E-2664) is work whose first deliverable is its own plan. It
	// is filed with only a brief, spawned into a session that plans it with the
	// user, and converted at approval to the do type it was planned as.
	TaskTypePlan TaskType = 6
	// TaskTypeRelease (E-2687) is a release of the project: the tasks that
	// ship in it link to it with `ships_in`, which gates it exactly as
	// `blocked_by` does. Id 7, not 6: E-2664's `plan` type took 6.
	TaskTypeRelease TaskType = 7
)

// Deliverable is what finished work of a type is.
type Deliverable string

const (
	// DeliverableLanded is a branch merged to main.
	DeliverableLanded Deliverable = "landed"
	// DeliverableOutcome is text on the task, read and accepted by the user.
	DeliverableOutcome Deliverable = "outcome"
	// DeliverableDescendants is the work of the task's descendants: an epic
	// never ships by doing its own work, and its status is derived from them.
	DeliverableDescendants Deliverable = "descendants"
	// DeliverableNone is a type that never finishes as itself: a plan task is
	// converted to its do type before any work is reported.
	DeliverableNone Deliverable = "none"
)

// Isolation is what claiming a task of the type creates for its session.
type Isolation string

const (
	// IsolationProjectWorktree is a git worktree of the project, on the task's
	// own branch.
	IsolationProjectWorktree Isolation = "project-worktree"
)

// Interaction is how a session works a task of the type with the user.
type Interaction string

const (
	// InteractionPlanDriven is work done from an approved plan.
	InteractionPlanDriven Interaction = "plan-driven"
	// InteractionCollaborative is work done in discussion with the user, from a
	// brief or context rather than a plan, so the framing alone is enough to
	// start it.
	InteractionCollaborative Interaction = "collaborative"
)

// DoneSignal is the status an agent sets to say "I am done; it is yours".
type DoneSignal string

const (
	DoneUnverified DoneSignal = "unverified"
	DoneUnreviewed DoneSignal = "unreviewed"
	// DoneNone: no agent step precedes acceptance (an epic's status is derived)
	// or the type never finishes as itself (plan).
	DoneNone DoneSignal = "none"
)

// Acceptance is the status that settles the work as actually done.
type Acceptance string

const (
	// AcceptConfirmedOrAssumed: the user confirms it, or use settles it.
	AcceptConfirmedOrAssumed Acceptance = "confirmed-or-assumed"
	AcceptCompleted          Acceptance = "completed"
	AcceptNone               Acceptance = "none"
)

// Lane is the path a type finishes through, derived from its done signal and
// acceptance.
type Lane string

const (
	// LaneVerification: unverified → confirmed/assumed. Deliverable is
	// behavior a user can test.
	LaneVerification Lane = "verification"
	// LaneReview: unreviewed → completed. Deliverable is an outcome nobody
	// downstream catches wrong, so a self-declared finish is not the last word.
	LaneReview Lane = "review"
	// LaneCompletion: straight to completed (an epic, whose status is derived).
	LaneCompletion Lane = "completion"
	// LaneNone: finishes in neither lane (plan).
	LaneNone Lane = "none"
)

// FramingField is the content slot whose text frames a task of the type.
type FramingField string

const (
	FramingBrief   FramingField = "brief"
	FramingContext FramingField = "context"
)

// VerbCategory is the lead-verb category a type's title must carry (E-1658).
type VerbCategory string

const (
	VerbAction        VerbCategory = "action"
	VerbInvestigation VerbCategory = "investigation"
	// VerbExempt: the title's verb category is not gated.
	VerbExempt VerbCategory = "none"
)

// Properties is everything a type declares. Each field states one fact about
// the type; Lane, Lands and SettlesOnLand are derived from them, not declared.
//
// How finished work leaves Endless is not a type property: it is the task's
// delivery (E-2787, internal/delivery). A type declares only which deliveries
// it allows and which one a task of it gets by default.
type Properties struct {
	Slug   string // machine slug, matches task_types.slug
	Label  string // human display string, matches task_types.label
	Letter string // one-letter indicator in status tables (E-2710)

	Deliverable Deliverable
	Isolation   Isolation
	Interaction Interaction
	DoneSignal  DoneSignal
	Acceptance  Acceptance

	// Deliveries is the set of deliveries a task of the type may have, and
	// DefaultDelivery the one it gets when neither it nor its project names
	// one. A plan task's delivery is the delivery of the task it becomes, so
	// the plan type allows the union of its plan targets' sets
	// (TestPlanDeliveriesAreItsTargets), and a plan task with a becomes type
	// is checked against that type's set.
	Deliveries      []delivery.Delivery
	DefaultDelivery delivery.Delivery

	// AutoSpawnable: the auto-spawn job (E-1814) may start a task of the type
	// without anyone asking. Only work a person verifies afterwards qualifies.
	AutoSpawnable bool
	// PlanTarget: a plan task may become a task of the type when its plan is
	// approved (E-2664).
	PlanTarget bool
	// RequiresVerifySuite: a land needs a passing user verify even when the
	// task has no suite (E-2262). A release lands through the verification
	// lane without one: what it ships was verified by the tasks shipping in it.
	RequiresVerifySuite bool
	// ConvertsOnApproval: the type is planned, not worked. Its session plans
	// it with the user, and approval converts it to the type it becomes
	// (E-2664). It cannot be claimed, and accepts --becomes.
	ConvertsOnApproval bool
	// MustItemize: a task of the type cannot be approved, spawned or set to
	// `unverified` without an active deliverable plan item.
	MustItemize bool
	// ShipsInRelease: a task of the type joins the open release when it
	// becomes `now` work in a project with releases on (E-2687).
	ShipsInRelease bool
	// CollectsShipments: tasks link to one of this type with `ships_in`
	// (E-2687); the type does not itself ship in one.
	CollectsShipments bool
	// RequiresJustification: a standalone task of the type (not under an
	// underway epic) must say why its work cannot be inline in a do-task
	// (E-1544).
	RequiresJustification bool
	// FramingField is the content slot that frames a task of the type.
	FramingField FramingField
	// TitleVerbCategory is the lead-verb category the title must carry.
	TitleVerbCategory VerbCategory
	// TitleNeedsLeadVerb: the title must lead with a verb. A release is named
	// for what it ships ("Next release"), not for an action.
	TitleNeedsLeadVerb bool
}

// types is THE table: the only place a type's properties are written.
var types = []struct {
	tt TaskType
	p  Properties
}{
	{TaskTypeTask, Properties{
		Slug: "todo", Label: "Todo", Letter: "T",
		Deliverable: DeliverableLanded, Isolation: IsolationProjectWorktree,
		Interaction: InteractionPlanDriven,
		Deliveries:  []delivery.Delivery{delivery.Land, delivery.PR, delivery.Upstream}, DefaultDelivery: delivery.Land,
		DoneSignal: DoneUnverified, Acceptance: AcceptConfirmedOrAssumed,
		AutoSpawnable: true, PlanTarget: true, RequiresVerifySuite: true,
		MustItemize: true, ShipsInRelease: true,
		FramingField: FramingContext, TitleVerbCategory: VerbAction, TitleNeedsLeadVerb: true,
	}},
	{TaskTypeBug, Properties{
		Slug: "bugfix", Label: "Bugfix", Letter: "F",
		Deliverable: DeliverableLanded, Isolation: IsolationProjectWorktree,
		Interaction: InteractionPlanDriven,
		Deliveries:  []delivery.Delivery{delivery.Land, delivery.PR, delivery.Upstream}, DefaultDelivery: delivery.Land,
		DoneSignal: DoneUnverified, Acceptance: AcceptConfirmedOrAssumed,
		AutoSpawnable: true, PlanTarget: true, RequiresVerifySuite: true,
		MustItemize: true, ShipsInRelease: true,
		FramingField: FramingContext, TitleVerbCategory: VerbAction, TitleNeedsLeadVerb: true,
	}},
	{TaskTypeResearch, Properties{
		Slug: "research", Label: "Research", Letter: "R",
		Deliverable: DeliverableOutcome, Isolation: IsolationProjectWorktree,
		Interaction: InteractionCollaborative,
		Deliveries:  []delivery.Delivery{delivery.Outcome}, DefaultDelivery: delivery.Outcome,
		DoneSignal: DoneUnreviewed, Acceptance: AcceptCompleted,
		RequiresJustification: true,
		FramingField:          FramingBrief, TitleVerbCategory: VerbInvestigation, TitleNeedsLeadVerb: true,
	}},
	{TaskTypeEpic, Properties{
		Slug: "epic", Label: "Epic", Letter: "E",
		Deliverable: DeliverableDescendants, Isolation: IsolationProjectWorktree,
		Interaction: InteractionCollaborative,
		Deliveries:  []delivery.Delivery{delivery.Land}, DefaultDelivery: delivery.Land,
		DoneSignal: DoneNone, Acceptance: AcceptCompleted,
		FramingField: FramingContext, TitleVerbCategory: VerbExempt, TitleNeedsLeadVerb: true,
	}},
	{TaskTypeBrainstorm, Properties{
		Slug: "brainstorm", Label: "Brainstorm", Letter: "B",
		Deliverable: DeliverableOutcome, Isolation: IsolationProjectWorktree,
		Interaction: InteractionCollaborative,
		Deliveries:  []delivery.Delivery{delivery.Outcome}, DefaultDelivery: delivery.Outcome,
		DoneSignal: DoneUnreviewed, Acceptance: AcceptCompleted,
		FramingField: FramingBrief, TitleVerbCategory: VerbInvestigation, TitleNeedsLeadVerb: true,
	}},
	{TaskTypePlan, Properties{
		Slug: "plan", Label: "Plan", Letter: "P",
		Deliverable: DeliverableNone, Isolation: IsolationProjectWorktree,
		Interaction: InteractionCollaborative,
		Deliveries:  []delivery.Delivery{delivery.Land, delivery.PR, delivery.Upstream}, DefaultDelivery: delivery.Land,
		DoneSignal: DoneNone, Acceptance: AcceptNone,
		ConvertsOnApproval: true,
		// A plan task becomes a todo or bugfix, so its title is theirs.
		FramingField: FramingBrief, TitleVerbCategory: VerbAction, TitleNeedsLeadVerb: true,
	}},
	{TaskTypeRelease, Properties{
		// "R" is research's; a release is what ships, so "S".
		Slug: "release", Label: "Release", Letter: "S",
		Deliverable: DeliverableLanded, Isolation: IsolationProjectWorktree,
		Interaction: InteractionPlanDriven,
		Deliveries:  []delivery.Delivery{delivery.Land}, DefaultDelivery: delivery.Land,
		DoneSignal: DoneUnverified, Acceptance: AcceptConfirmedOrAssumed,
		CollectsShipments: true,
		FramingField:      FramingContext, TitleVerbCategory: VerbExempt, TitleNeedsLeadVerb: false,
	}},
}

// Props returns the type's declared properties; the zero Properties for a
// value outside the enum.
func (t TaskType) Props() Properties {
	for _, row := range types {
		if row.tt == t {
			return row.p
		}
	}
	return Properties{}
}

// PropsOf returns the properties of the type with this slug (legacy aliases
// included); the zero Properties for an empty or unknown slug, which answers
// false to every boolean and matches no enumerated value.
func PropsOf(slug string) Properties {
	tt, err := Parse(slug)
	if err != nil {
		return Properties{}
	}
	return tt.Props()
}

// Lane derives the finishing lane from the done signal and acceptance.
func (p Properties) Lane() Lane {
	switch {
	case p.DoneSignal == DoneUnverified:
		return LaneVerification
	case p.DoneSignal == DoneUnreviewed:
		return LaneReview
	case p.DoneSignal == DoneNone && p.Acceptance == AcceptCompleted:
		return LaneCompletion
	default:
		return LaneNone
	}
}

// Lands reports whether a task of the type has a branch of its own work to
// deliver at all (E-2262): its deliverable is landed code, or an epic's
// descendants. Whether `worktree land` merges it, or `worktree push` submits
// it, is the task's delivery (E-2787).
func (p Properties) Lands() bool {
	return p.Deliverable == DeliverableLanded || p.Deliverable == DeliverableDescendants
}

// AllowsDelivery reports whether a task of the type may have delivery d.
func (p Properties) AllowsDelivery(d delivery.Delivery) bool {
	return delivery.Contains(p.Deliveries, d)
}

// SettlesOnLand reports whether a successful land sets a task of the type to
// `assumed` (E-2262): work in the verification lane is merged and verified,
// and further confirmation comes from use. An epic lands but does not settle.
func (p Properties) SettlesOnLand() bool {
	return p.Lane() == LaneVerification
}

// String returns the lowercase machine slug (matches task_types.slug).
func (t TaskType) String() string {
	if s := t.Props().Slug; s != "" {
		return s
	}
	return fmt.Sprintf("TaskType(%d)", int(t))
}

// Label returns the human display string (matches task_types.label).
func (t TaskType) Label() string { return t.Props().Label }

// Letter returns the one-letter type indicator `session status`, `session
// monitor` and `project status` draw in their type column (E-2710). A test
// over All() fails on an empty or shared one.
func (t TaskType) Letter() string { return t.Props().Letter }

// AutoSpawnable reports Properties.AutoSpawnable for the type.
func (t TaskType) AutoSpawnable() bool { return t.Props().AutoSpawnable }

// Lands reports Properties.Lands for the type.
func (t TaskType) Lands() bool { return t.Props().Lands() }

// PlanTarget reports Properties.PlanTarget for the type.
func (t TaskType) PlanTarget() bool { return t.Props().PlanTarget }

// RequiresVerifySuite reports Properties.RequiresVerifySuite for the type.
func (t TaskType) RequiresVerifySuite() bool { return t.Props().RequiresVerifySuite }

// SettlesOnLand reports Properties.SettlesOnLand for the type.
func (t TaskType) SettlesOnLand() bool { return t.Props().SettlesOnLand() }

// Lane reports Properties.Lane for the type.
func (t TaskType) Lane() Lane { return t.Props().Lane() }

// PlanTargets returns the slugs PlanTarget accepts, in id order, for messages.
func PlanTargets() []string {
	return Where(func(p Properties) bool { return p.PlanTarget })
}

// Where returns the slugs of every type whose properties satisfy match, in id
// order — for messages and SQL lists that name the types sharing a property.
func Where(match func(Properties) bool) []string {
	var out []string
	for _, tt := range All() {
		if p := tt.Props(); match(p) {
			out = append(out, p.Slug)
		}
	}
	return out
}

// InLane returns the types that finish through lane, in id order.
func InLane(lane Lane) []TaskType {
	var out []TaskType
	for _, tt := range All() {
		if tt.Lane() == lane {
			out = append(out, tt)
		}
	}
	return out
}

// Parse converts a slug from CLI / external input to a TaskType. Returns an
// error for unknown slugs.
//
// The legacy slugs 'task' and 'bug' are accepted as aliases for their
// current names 'todo' and 'bugfix'. type_id is a stable integer
// (TaskTypeTask=1, TaskTypeBug=2) and historical `task.created` /
// `task.fields_updated` events carry the OLD slug string; every replay path
// resolves the type through this one chokepoint (executor + projectorTypeID),
// so accepting the aliases lets those events replay to the correct type_id
// with no DB rewrite. String() still emits only the current 'todo'/'bugfix'.
func Parse(s string) (TaskType, error) {
	switch s {
	case "task":
		return TaskTypeTask, nil
	case "bug":
		return TaskTypeBug, nil
	}
	for _, row := range types {
		if row.p.Slug == s {
			return row.tt, nil
		}
	}
	return 0, fmt.Errorf("tasktype: invalid task type %q (valid: %s)", s, strings.Join(Slugs(), ", "))
}

// Validate returns an error if s is not a recognized slug. Used by the events
// write path before the DB is touched.
func Validate(s string) error {
	_, err := Parse(s)
	return err
}

// All returns the canonical set in id order. Used by VerifyIntegrity and by
// callers that need to enumerate the enum (e.g., to render a picker).
func All() []TaskType {
	out := make([]TaskType, len(types))
	for i, row := range types {
		out[i] = row.tt
	}
	return out
}

// Slugs returns every type's slug, in id order.
func Slugs() []string {
	return Where(func(Properties) bool { return true })
}

// Property is one column of the table as data: its name (which is also its
// task_types column and the name `endless-go task-type` takes), and its value
// for a type rendered as text. Bool properties render "true"/"false".
type Property struct {
	Name  string
	Bool  bool
	Value func(Properties) string
}

func boolProp(name string, f func(Properties) bool) Property {
	return Property{Name: name, Bool: true, Value: func(p Properties) string {
		if f(p) {
			return "true"
		}
		return "false"
	}}
}

func textProp(name string, f func(Properties) string) Property {
	return Property{Name: name, Value: f}
}

// Registry lists every property, declared and derived, each mirrored into a
// task_types column of the same name. One entry per property: VerifyIntegrity,
// the task-type subcommand and the Python client all read this list, so a
// property added here reaches all three.
var Registry = []Property{
	textProp("deliverable", func(p Properties) string { return string(p.Deliverable) }),
	textProp("isolation", func(p Properties) string { return string(p.Isolation) }),
	textProp("interaction", func(p Properties) string { return string(p.Interaction) }),
	textProp("done_signal", func(p Properties) string { return string(p.DoneSignal) }),
	textProp("acceptance", func(p Properties) string { return string(p.Acceptance) }),
	textProp("lane", func(p Properties) string { return string(p.Lane()) }),
	boolProp("auto_spawnable", func(p Properties) bool { return p.AutoSpawnable }),
	boolProp("lands", Properties.Lands),
	boolProp("requires_verify_suite", func(p Properties) bool { return p.RequiresVerifySuite }),
	boolProp("settles_on_land", Properties.SettlesOnLand),
	boolProp("plan_target", func(p Properties) bool { return p.PlanTarget }),
	boolProp("converts_on_approval", func(p Properties) bool { return p.ConvertsOnApproval }),
	boolProp("must_itemize", func(p Properties) bool { return p.MustItemize }),
	boolProp("ships_in_release", func(p Properties) bool { return p.ShipsInRelease }),
	boolProp("collects_shipments", func(p Properties) bool { return p.CollectsShipments }),
	boolProp("requires_justification", func(p Properties) bool { return p.RequiresJustification }),
	textProp("framing_field", func(p Properties) string { return string(p.FramingField) }),
	textProp("title_verb_category", func(p Properties) string { return string(p.TitleVerbCategory) }),
	boolProp("title_needs_lead_verb", func(p Properties) bool { return p.TitleNeedsLeadVerb }),
	textProp("deliveries", func(p Properties) string { return delivery.Join(p.Deliveries) }),
	textProp("default_delivery", func(p Properties) string { return p.DefaultDelivery.String() }),
}

// LookupProperty returns the named property, or false.
func LookupProperty(name string) (Property, bool) {
	for _, p := range Registry {
		if p.Name == name {
			return p, true
		}
	}
	return Property{}, false
}

// PropertyNames returns every property name, in Registry order.
func PropertyNames() []string {
	out := make([]string, len(Registry))
	for i, p := range Registry {
		out[i] = p.Name
	}
	return out
}

// sqlValue renders a property's value as its task_types column holds it:
// 1/0 for a bool, the text otherwise.
func (p Property) sqlValue(props Properties) string {
	v := p.Value(props)
	if !p.Bool {
		return v
	}
	if v == "true" {
		return "1"
	}
	return "0"
}

// VerifyIntegrity asserts that the task_types SQL table matches the Go table.
// Runs once at startup (from monitor.DB() after the seeds apply). Returns an
// error on any drift: a type with no matching row, a slug, label or property
// mismatch, or a task_types row whose id does not match any constant.
// Callers are expected to hard-fail the process.
func VerifyIntegrity(db *sql.DB) error {
	cols := append([]string{"id", "slug", "label"}, PropertyNames()...)
	rows, err := db.Query(`SELECT ` + strings.Join(cols, ", ") + ` FROM task_types`)
	if err != nil {
		return fmt.Errorf("tasktype: query task_types: %w", err)
	}
	defer rows.Close()

	byID := make(map[int][]string)
	for rows.Next() {
		var id int
		vals := make([]sql.NullString, len(cols)-1)
		dest := make([]any, len(cols))
		dest[0] = &id
		for i := range vals {
			dest[i+1] = &vals[i]
		}
		if err := rows.Scan(dest...); err != nil {
			return fmt.Errorf("tasktype: scan task_types row: %w", err)
		}
		strs := make([]string, len(vals))
		for i, v := range vals {
			strs[i] = v.String
		}
		byID[id] = strs
	}
	if err := rows.Err(); err != nil {
		return fmt.Errorf("tasktype: iterate task_types: %w", err)
	}

	for _, tt := range All() {
		r, ok := byID[int(tt)]
		if !ok {
			return fmt.Errorf("tasktype: enum constant %s (id=%d) missing from task_types table",
				tt.String(), int(tt))
		}
		props := tt.Props()
		if r[0] != props.Slug {
			return fmt.Errorf("tasktype: id=%d slug mismatch: enum=%q, table=%q",
				int(tt), props.Slug, r[0])
		}
		if r[1] != props.Label {
			return fmt.Errorf("tasktype: id=%d label mismatch: enum=%q, table=%q",
				int(tt), props.Label, r[1])
		}
		for i, prop := range Registry {
			if want, got := prop.sqlValue(props), r[i+2]; want != got {
				return fmt.Errorf("tasktype: id=%d %s mismatch: enum=%q, table=%q",
					int(tt), prop.Name, want, got)
			}
		}
		delete(byID, int(tt))
	}

	for id, r := range byID {
		return fmt.Errorf("tasktype: task_types row id=%d slug=%q has no matching enum constant",
			id, r[0])
	}

	return nil
}
