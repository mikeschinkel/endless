// Package taskdelivery resolves a task's delivery from the database and its
// project's .endless/config.json (E-2787). internal/delivery holds the enum
// and the inheritance rule; this package gathers the inputs: the task's own
// delivery_id, its type (or, for a plan task, the type it becomes), and the
// project's `delivery` and `receiver_uses_endless` settings.
package taskdelivery

import (
	"database/sql"
	"fmt"

	"github.com/mikeschinkel/go-dt"

	"github.com/mikeschinkel/endless/internal/config"
	"github.com/mikeschinkel/endless/internal/delivery"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/settings"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

// The project settings this package reads.
const (
	DeliverySetting            settings.ID = "delivery"
	ReceiverUsesEndlessSetting settings.ID = "receiver_uses_endless"
)

// Settings declares the two project-only keys.
type Settings struct{}

// Settings declares `delivery` (a delivery slug) and `receiver_uses_endless`
// (an opt-in). For both, a key absent from the file is not the registered
// default: it defers to the task's type and delivery (see Resolve).
func (Settings) Settings() []settings.Setting {
	return []settings.Setting{
		{
			ID:      DeliverySetting,
			Feature: "delivery",
			Files:   settings.ProjectFile,
			Kind:    settings.ChoiceKind,
			Choices: delivery.Slugs(),
			// Registered as land, the default every implementation type
			// declares. Unset in the file is what really applies: each task
			// then takes its own type's default (outcome for research).
			Default: delivery.Land.String(),
		},
		{
			ID:      ReceiverUsesEndlessSetting,
			Feature: "delivery",
			Files:   settings.ProjectFile,
			Kind:    settings.OptInKind,
			// Registered as on, pr's default. Unset in the file is what really
			// applies: each delivery keeps its own default (upstream: off).
			Default: settings.OnText,
		},
	}
}

var _ settings.Provider = Settings{}

func init() {
	settings.Register(Settings{}.Settings()...)
}

// Project is what a project's config says about delivery.
type Project struct {
	// Default is the project's default delivery; 0 when it names none or an
	// unknown slug.
	Default delivery.Delivery
	// ReceiverUsesEndless is the project's override; nil when unset.
	ReceiverUsesEndless *bool
}

// ProjectConfig reads the project-only delivery settings of the project at
// root. A missing or unreadable file sets nothing.
func ProjectConfig(root string) Project {
	var p Project
	if root == "" {
		return p
	}
	cfg, err := config.LoadProject(dt.DirPath(root))
	if err != nil || cfg == nil {
		return p
	}
	if d, err := delivery.Parse(cfg.Delivery); err == nil {
		p.Default = d
	}
	if o, err := settings.ParseOptIn(string(cfg.ReceiverUsesEndless)); err == nil && o != settings.Unset {
		v := o.IsOn()
		p.ReceiverUsesEndless = &v
	}
	return p
}

// Bounds returns the deliveries a task may have, and its type's default: its
// own type's, or for a type that converts on approval (plan) and has a
// becomes type, that type's (a plan task's delivery is the delivery of the
// task it becomes).
func Bounds(tt, becomes tasktype.TaskType) ([]delivery.Delivery, delivery.Delivery) {
	p := tt.Props()
	if p.ConvertsOnApproval && becomes != 0 {
		p = becomes.Props()
	}
	return p.Deliveries, p.DefaultDelivery
}

// Allowed reports whether a task of type tt (becoming becomes, for a plan
// task) may have delivery d, and returns the allowed set for messages.
func Allowed(tt, becomes tasktype.TaskType, d delivery.Delivery) (bool, []delivery.Delivery) {
	set, _ := Bounds(tt, becomes)
	return delivery.Contains(set, d), set
}

// Resolve applies the inheritance rule to a task's inputs.
func Resolve(tt, becomes tasktype.TaskType, own delivery.Delivery, proj Project) delivery.Resolution {
	set, def := Bounds(tt, becomes)
	return delivery.Resolve(delivery.ResolveInput{
		Task:                       own,
		ProjectDefault:             proj.Default,
		ProjectReceiverUsesEndless: proj.ReceiverUsesEndless,
		Allowed:                    set,
		TypeDefault:                def,
	})
}

// Querier is the read side of *sql.DB and *sql.Tx.
type Querier interface {
	QueryRow(query string, args ...any) *sql.Row
}

// Task is a task's delivery inputs and their resolution.
type Task struct {
	Type       tasktype.TaskType
	Becomes    tasktype.TaskType
	Own        delivery.Delivery
	Root       string
	Resolution delivery.Resolution
}

// ForTask reads the task's row and its project's config and resolves its
// delivery. A NULL type_id is the default type, as everywhere else.
func ForTask(q Querier, taskID any) (Task, error) {
	var typeID, becomesID, deliveryID sql.NullInt64
	var root sql.NullString
	err := q.QueryRow(`SELECT t.type_id, t.becomes_type_id, t.delivery_id, p.path
		FROM tasks t LEFT JOIN projects p ON p.id = t.project_id
		WHERE t.id = ?`, taskID).Scan(&typeID, &becomesID, &deliveryID, &root)
	if err != nil {
		return Task{}, fmt.Errorf("taskdelivery: load task %v: %w", taskID, err)
	}
	// A stored project path may be home-relative (`~/…`, E-2011); the config
	// file is read from the resolved one.
	resolved, err := monitor.ResolvedProjectPath(root.String)
	if err != nil {
		return Task{}, fmt.Errorf("taskdelivery: task %v: %w", taskID, err)
	}
	t := Task{Type: tasktype.TaskTypeTask, Root: resolved}
	if typeID.Valid {
		t.Type = tasktype.TaskType(typeID.Int64)
	}
	if becomesID.Valid {
		t.Becomes = tasktype.TaskType(becomesID.Int64)
	}
	if deliveryID.Valid {
		t.Own = delivery.Delivery(deliveryID.Int64)
	}
	t.Resolution = Resolve(t.Type, t.Becomes, t.Own, ProjectConfig(t.Root))
	return t, nil
}
