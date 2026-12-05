// Package delivery defines the Delivery Go enum (E-2787): where a task's
// finished work goes, and who merges it. It is the source of truth for the
// deliveries SQL table and tasks.delivery_id (ED-1506: const-in-code is the
// source, the table mirrors it, VerifyIntegrity fails closed on drift).
//
// Delivery is an axis of its own, orthogonal to task type: type says what kind
// of work a task is, delivery says where the work goes when it is done. An
// upstream fix is still a bugfix. Each type declares which deliveries it allows
// and its default (internal/tasktype); a project may name a default in its
// .endless/config.json; a task may set its own.
//
// ED-1623: code branches on what a delivery declares, never on which delivery
// it is. Ask whether a task's delivery merges locally, not whether it is
// `land`. TestNoDeliveryNameBranches guards it.
//
// Adding a delivery = add an enum constant and its row in deliveries below,
// plus its seed row in internal/schema/seeds.sql and schema.sql. Adding a
// property = add a field, its value in every row, a Registry entry and a
// deliveries column.
package delivery

import (
	"database/sql"
	"fmt"
	"strings"
)

// Delivery is the closed enumeration of delivery values.
type Delivery int

const (
	// Land merges the task's branch into this project's base branch: Endless's
	// behaviour before deliveries existed, and the default.
	Land Delivery = 1
	// PR submits the task's branch as a pull request that the user's team (or
	// client) merges.
	PR Delivery = 2
	// Upstream submits the work at arm's length to a maintainer outside the
	// user's team.
	Upstream Delivery = 3
	// Outcome is findings read inside Endless: research and brainstorm work.
	Outcome Delivery = 4
)

// Properties is everything a delivery declares.
type Properties struct {
	Slug  string // machine slug, matches deliveries.slug
	Label string // human display string, matches deliveries.label

	// MergesLocally: `worktree land` merges the task's branch into the
	// project's base branch.
	MergesLocally bool
	// SubmitsExternally: `worktree push` submits the work to someone outside
	// Endless, who merges or closes it, and the task waits on them in
	// `awaiting`.
	SubmitsExternally bool
	// ReceiverUsesEndless is the default answer to "do the people who merge
	// this work use Endless?" for a delivery that submits externally. A
	// project overrides it with receiver_uses_endless in .endless/config.json.
	// When they do not, the submission needs a clean branch (E-2789).
	ReceiverUsesEndless bool
	// SettlesAs is the status that settles the work once it has gone where it
	// goes.
	SettlesAs string
}

// deliveries is THE table: the only place a delivery's properties are written.
var deliveries = []struct {
	d Delivery
	p Properties
}{
	{Land, Properties{
		Slug: "land", Label: "Land",
		MergesLocally: true, SettlesAs: "assumed",
	}},
	{PR, Properties{
		Slug: "pr", Label: "Pull request",
		SubmitsExternally: true, ReceiverUsesEndless: true, SettlesAs: "merged",
	}},
	{Upstream, Properties{
		Slug: "upstream", Label: "Upstream",
		SubmitsExternally: true, ReceiverUsesEndless: false, SettlesAs: "merged",
	}},
	{Outcome, Properties{
		Slug: "outcome", Label: "Outcome",
		SettlesAs: "completed",
	}},
}

// Props returns the delivery's declared properties; the zero Properties for a
// value outside the enum.
func (d Delivery) Props() Properties {
	for _, row := range deliveries {
		if row.d == d {
			return row.p
		}
	}
	return Properties{}
}

// String returns the machine slug (matches deliveries.slug).
func (d Delivery) String() string {
	if s := d.Props().Slug; s != "" {
		return s
	}
	return fmt.Sprintf("Delivery(%d)", int(d))
}

// Label returns the human display string.
func (d Delivery) Label() string { return d.Props().Label }

// Parse converts a slug from CLI or external input to a Delivery.
func Parse(s string) (Delivery, error) {
	for _, row := range deliveries {
		if row.p.Slug == s {
			return row.d, nil
		}
	}
	return 0, fmt.Errorf("delivery: invalid delivery %q (valid: %s)", s, strings.Join(Slugs(), ", "))
}

// All returns every delivery in id order.
func All() []Delivery {
	out := make([]Delivery, len(deliveries))
	for i, row := range deliveries {
		out[i] = row.d
	}
	return out
}

// Slugs returns every delivery's slug, in id order.
func Slugs() []string {
	return Where(func(Properties) bool { return true })
}

// Where returns the slugs of every delivery whose properties satisfy match, in
// id order: for messages and SQL lists naming the deliveries sharing a
// property.
func Where(match func(Properties) bool) []string {
	var out []string
	for _, d := range All() {
		if p := d.Props(); match(p) {
			out = append(out, p.Slug)
		}
	}
	return out
}

// InWhere returns every delivery whose properties satisfy match, in id order.
func InWhere(match func(Properties) bool) []Delivery {
	var out []Delivery
	for _, d := range All() {
		if match(d.Props()) {
			out = append(out, d)
		}
	}
	return out
}

// Join renders a set of deliveries as the comma-separated slugs the
// task_types columns hold.
func Join(ds []Delivery) string {
	s := make([]string, len(ds))
	for i, d := range ds {
		s[i] = d.String()
	}
	return strings.Join(s, ",")
}

// Contains reports whether ds holds d.
func Contains(ds []Delivery, d Delivery) bool {
	for _, x := range ds {
		if x == d {
			return true
		}
	}
	return false
}

// Source names where a task's resolved delivery came from.
type Source string

const (
	SourceTask    Source = "task"
	SourceProject Source = "project"
	SourceType    Source = "type"
)

// Resolution is a task's delivery after inheritance, and what follows from it.
type Resolution struct {
	Delivery Delivery
	Source   Source
	// ReceiverUsesEndless is the project's override when it set one, else the
	// delivery's default.
	ReceiverUsesEndless bool
}

// NeedsCleanBranch reports whether a submission must be built free of
// Endless: the work goes to someone outside Endless who does not use it.
func (r Resolution) NeedsCleanBranch() bool {
	return r.Delivery.Props().SubmitsExternally && !r.ReceiverUsesEndless
}

// ResolveInput is what resolution needs, gathered by the caller.
type ResolveInput struct {
	// Task is the task's own delivery; 0 when it inherits.
	Task Delivery
	// ProjectDefault is the project's configured default; 0 when none.
	ProjectDefault Delivery
	// ProjectReceiverUsesEndless is the project's override; nil when none.
	ProjectReceiverUsesEndless *bool
	// Allowed is the set the task's type allows (for a plan task with a
	// becomes type, that type's set); TypeDefault is the type's default.
	Allowed     []Delivery
	TypeDefault Delivery
}

// Resolve applies the inheritance rule: the task's own delivery when set,
// else the project default when the type allows it, else the type's default.
func Resolve(in ResolveInput) Resolution {
	r := Resolution{Delivery: in.TypeDefault, Source: SourceType}
	switch {
	case in.Task != 0:
		r.Delivery, r.Source = in.Task, SourceTask
	case in.ProjectDefault != 0 && Contains(in.Allowed, in.ProjectDefault):
		r.Delivery, r.Source = in.ProjectDefault, SourceProject
	}
	r.ReceiverUsesEndless = r.Delivery.Props().ReceiverUsesEndless
	if in.ProjectReceiverUsesEndless != nil {
		r.ReceiverUsesEndless = *in.ProjectReceiverUsesEndless
	}
	return r
}

// Property is one column of the table as data, like tasktype.Property.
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

// Registry lists every property, each mirrored into a deliveries column of
// the same name.
var Registry = []Property{
	boolProp("merges_locally", func(p Properties) bool { return p.MergesLocally }),
	boolProp("submits_externally", func(p Properties) bool { return p.SubmitsExternally }),
	boolProp("receiver_uses_endless", func(p Properties) bool { return p.ReceiverUsesEndless }),
	{Name: "settles_as", Value: func(p Properties) string { return p.SettlesAs }},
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

// VerifyIntegrity asserts that the deliveries SQL table matches the Go table.
// Runs once at startup; callers hard-fail the process on an error.
func VerifyIntegrity(db *sql.DB) error {
	cols := append([]string{"id", "slug", "label"}, PropertyNames()...)
	rows, err := db.Query(`SELECT ` + strings.Join(cols, ", ") + ` FROM deliveries`)
	if err != nil {
		return fmt.Errorf("delivery: query deliveries: %w", err)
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
			return fmt.Errorf("delivery: scan deliveries row: %w", err)
		}
		strs := make([]string, len(vals))
		for i, v := range vals {
			strs[i] = v.String
		}
		byID[id] = strs
	}
	if err := rows.Err(); err != nil {
		return fmt.Errorf("delivery: iterate deliveries: %w", err)
	}

	for _, d := range All() {
		r, ok := byID[int(d)]
		if !ok {
			return fmt.Errorf("delivery: enum constant %s (id=%d) missing from deliveries table", d, int(d))
		}
		props := d.Props()
		if r[0] != props.Slug {
			return fmt.Errorf("delivery: id=%d slug mismatch: enum=%q, table=%q", int(d), props.Slug, r[0])
		}
		if r[1] != props.Label {
			return fmt.Errorf("delivery: id=%d label mismatch: enum=%q, table=%q", int(d), props.Label, r[1])
		}
		for i, prop := range Registry {
			if want, got := prop.sqlValue(props), r[i+2]; want != got {
				return fmt.Errorf("delivery: id=%d %s mismatch: enum=%q, table=%q", int(d), prop.Name, want, got)
			}
		}
		delete(byID, int(d))
	}
	for id, r := range byID {
		return fmt.Errorf("delivery: deliveries row id=%d slug=%q has no matching enum constant", id, r[0])
	}
	return nil
}
