// Package prcmd implements `endless-go pr` (E-2787): the cross-project view
// of every task whose delivery submits its work outside Endless (a pull
// request for the user's team, or upstream for a maintainer), from the plan
// stage through `awaiting`, plus recently merged or declined ones. A planned
// pull request is listed before anything is submitted, so it cannot get lost.
//
// It also carries the forge verbs the Python CLI's `worktree push` and
// `pr sync` use, so `gh` is driven from one place (internal/forge).
package prcmd

import (
	"database/sql"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/mikeschinkel/endless/internal/delivery"
	"github.com/mikeschinkel/endless/internal/forge"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/taskdelivery"
	"github.com/mikeschinkel/endless/internal/taskstatus"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

// Row is one task in the PR view.
type Row struct {
	ID       int64  `json:"id"`
	Project  string `json:"project"`
	Title    string `json:"title"`
	Type     string `json:"type"`
	Status   string `json:"status"`
	Delivery string `json:"delivery"`
	Source   string `json:"delivery_source"`
	PRURL    string `json:"pr_url,omitempty"`
	// WaitingOn is the stored value; Waits resolves it for the viewer. A task
	// in any status but `awaiting` waits on whoever holds it in Endless.
	WaitingOn string        `json:"waiting_on,omitempty"`
	Waits     forge.Waiting `json:"waits"`
	// SplitFrom is the task this one was split off from, when it was.
	SplitFrom int64  `json:"split_from,omitempty"`
	Updated   string `json:"updated"`

	group int64
	band  int
}

// Options narrow the view.
type Options struct {
	// Project limits it to one project; empty means every project.
	Project string
	// Days is how far back a merged or declined task stays listed.
	Days int
	// Viewer resolves who an awaiting task waits on against the forge; off
	// in tests and in --json dumps that must not call out.
	Viewer bool
}

// Rows reads every task whose resolved delivery submits externally.
func Rows(db *sql.DB, o Options) ([]Row, error) {
	if o.Days <= 0 {
		o.Days = 30
	}
	cutoff := time.Now().AddDate(0, 0, -o.Days).UTC().Format("2006-01-02T15:04:05")
	args := []any{}
	query := `SELECT t.id, p.name, p.path, t.title, t.type_id, t.becomes_type_id, t.delivery_id,
	                 t.status, COALESCE(t.pr_url, ''), COALESCE(t.waiting_on, ''), t.updated_at
	            FROM live_tasks t JOIN projects p ON p.id = t.project_id
	           WHERE p.status != 'forgotten'`
	if o.Project != "" {
		query += ` AND p.name = ?`
		args = append(args, o.Project)
	}
	rs, err := db.Query(query+` ORDER BY t.id`, args...)
	if err != nil {
		return nil, fmt.Errorf("pr: read tasks: %w", err)
	}
	type raw struct {
		row                       Row
		root                      string
		typeID, becomes, delivery sql.NullInt64
	}
	var raws []raw
	for rs.Next() {
		var r raw
		if err = rs.Scan(&r.row.ID, &r.row.Project, &r.root, &r.row.Title, &r.typeID, &r.becomes,
			&r.delivery, &r.row.Status, &r.row.PRURL, &r.row.WaitingOn, &r.row.Updated); err != nil {
			rs.Close()
			return nil, fmt.Errorf("pr: scan task: %w", err)
		}
		raws = append(raws, r)
	}
	rs.Close()
	if err = rs.Err(); err != nil {
		return nil, fmt.Errorf("pr: read tasks: %w", err)
	}

	splits, err := splitOrigins(db)
	if err != nil {
		return nil, err
	}
	configs := map[string]taskdelivery.Project{}
	var out []Row
	for _, r := range raws {
		if taskstatus.Has(taskstatus.Terminal, r.row.Status) {
			if r.row.Status != taskstatus.Merged && r.row.Status != taskstatus.Declined {
				continue
			}
			if r.row.Updated < cutoff {
				continue
			}
		}
		cfg, ok := configs[r.root]
		if !ok {
			resolved, rerr := monitor.ResolvedProjectPath(r.root)
			if rerr == nil {
				cfg = taskdelivery.ProjectConfig(resolved)
			}
			configs[r.root] = cfg
		}
		tt := tasktype.TaskTypeTask
		if r.typeID.Valid {
			tt = tasktype.TaskType(r.typeID.Int64)
		}
		var becomes tasktype.TaskType
		if r.becomes.Valid {
			becomes = tasktype.TaskType(r.becomes.Int64)
		}
		var own delivery.Delivery
		if r.delivery.Valid {
			own = delivery.Delivery(r.delivery.Int64)
		}
		res := taskdelivery.Resolve(tt, becomes, own, cfg)
		if !res.Delivery.Props().SubmitsExternally {
			continue
		}
		row := r.row
		row.Type = tt.String()
		row.Delivery = res.Delivery.String()
		row.Source = string(res.Source)
		row.SplitFrom = splits[row.ID]
		row.group = origin(row.ID, splits)
		row.band = band(row.Status)
		switch {
		case row.Status != taskstatus.Awaiting:
			row.Waits = forge.Waiting{Viewer: true, Label: "you"}
		case o.Viewer:
			row.Waits = forge.WaitsOn(row.WaitingOn, row.PRURL)
		default:
			row.Waits = forge.Waiting{Label: row.WaitingOn}
		}
		out = append(out, row)
	}
	sort.SliceStable(out, func(i, j int) bool {
		a, b := out[i], out[j]
		if a.band != b.band {
			return a.band < b.band
		}
		if a.group != b.group {
			return a.group < b.group
		}
		return a.ID < b.ID
	})
	return out, nil
}

// band orders the view: waiting on someone outside, then in progress, then
// planned, then recently settled.
func band(status string) int {
	switch {
	case status == taskstatus.Awaiting:
		return 0
	case taskstatus.Has(taskstatus.Terminal, status):
		return 3
	case taskstatus.Has(taskstatus.Active, status) || status == taskstatus.Revisit:
		return 1
	default:
		return 2
	}
}

// splitOrigins maps each task to the task it was split from.
func splitOrigins(db *sql.DB) (map[int64]int64, error) {
	rs, err := db.Query(`SELECT source_id, target_id FROM task_deps WHERE dep_type = 'split_from'`)
	if err != nil {
		return nil, fmt.Errorf("pr: read splits: %w", err)
	}
	defer rs.Close()
	out := map[int64]int64{}
	for rs.Next() {
		var s, t int64
		if err = rs.Scan(&s, &t); err != nil {
			return nil, fmt.Errorf("pr: scan split: %w", err)
		}
		out[s] = t
	}
	return out, rs.Err()
}

// origin follows split_from to the first task of a split, so a split's
// pieces sort together.
func origin(id int64, splits map[int64]int64) int64 {
	seen := map[int64]bool{}
	for {
		next, ok := splits[id]
		if !ok || seen[next] {
			return id
		}
		seen[id] = true
		id = next
	}
}

// shortPR renders a PR URL as owner/name#N, or the URL when it is not one.
func shortPR(url string) string {
	if url == "" {
		return "—"
	}
	if repo, ok := forge.RepoOf(url); ok {
		if i := strings.LastIndex(url, "/"); i >= 0 {
			return repo + "#" + url[i+1:]
		}
	}
	return url
}

// Matching returns the ids of every live task, in one project or all, whose
// resolved delivery is in want: what `task list --delivery` filters on, since
// resolution needs the project's config and only Go reads it.
func Matching(db *sql.DB, project string, want []delivery.Delivery) ([]int64, error) {
	query := `SELECT t.id, p.path, t.type_id, t.becomes_type_id, t.delivery_id
	            FROM live_tasks t JOIN projects p ON p.id = t.project_id`
	var args []any
	if project != "" {
		query += ` WHERE p.name = ?`
		args = append(args, project)
	}
	rs, err := db.Query(query+` ORDER BY t.id`, args...)
	if err != nil {
		return nil, fmt.Errorf("pr: read tasks: %w", err)
	}
	defer rs.Close()
	configs := map[string]taskdelivery.Project{}
	ids := []int64{}
	for rs.Next() {
		var id int64
		var root string
		var typeID, becomesID, deliveryID sql.NullInt64
		if err = rs.Scan(&id, &root, &typeID, &becomesID, &deliveryID); err != nil {
			return nil, fmt.Errorf("pr: scan task: %w", err)
		}
		cfg, ok := configs[root]
		if !ok {
			if resolved, rerr := monitor.ResolvedProjectPath(root); rerr == nil {
				cfg = taskdelivery.ProjectConfig(resolved)
			}
			configs[root] = cfg
		}
		tt := tasktype.TaskTypeTask
		if typeID.Valid {
			tt = tasktype.TaskType(typeID.Int64)
		}
		var becomes tasktype.TaskType
		if becomesID.Valid {
			becomes = tasktype.TaskType(becomesID.Int64)
		}
		var own delivery.Delivery
		if deliveryID.Valid {
			own = delivery.Delivery(deliveryID.Int64)
		}
		if delivery.Contains(want, taskdelivery.Resolve(tt, becomes, own, cfg).Delivery) {
			ids = append(ids, id)
		}
	}
	return ids, rs.Err()
}
