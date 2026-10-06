package monitor

import (
	"database/sql"
	"errors"
	"fmt"
)

// EntityOwner is the project an existing entity belongs to: its name, which is
// stamped on the entity's events, and its resolved root, whose ledger and repo
// those events are written and committed to.
type EntityOwner struct {
	Name string
	Root string
}

// ErrEntityNotFound reports that the named entity has no row, so it has no
// project to report.
var ErrEntityNotFound = errors.New("entity not found")

// entityProjectQueries maps each entity type whose project is derived from the
// entity (E-2216) to the query that finds its project id. A task question
// belongs to its task's project. Removed tasks are still looked up through
// `tasks`, not live_tasks: an event about a removed task (a restore, a late
// landing) still belongs to the project that owns it.
var entityProjectQueries = map[string]string{
	"task":          `SELECT project_id FROM tasks WHERE id = ?`,
	"decision":      `SELECT project_id FROM decisions WHERE id = ?`,
	"task_question": `SELECT t.project_id FROM task_questions q JOIN tasks t ON t.id = q.task_id WHERE q.id = ?`,
}

// OwnsProject reports whether events about entityType take their project from
// the entity rather than from the caller.
func OwnsProject(entityType string) bool {
	_, ok := entityProjectQueries[entityType]
	return ok
}

// EntityProject returns the project that owns an existing entity. It is the
// one place the entity → project question is answered (E-2216), so the storage
// split (E-2215), which moves these rows into per-project databases, changes
// only this function. It returns ErrEntityNotFound when the entity has no row,
// and an error for an entity type OwnsProject does not accept.
func EntityProject(entityType, entityID string) (EntityOwner, error) {
	db, err := DB()
	if err != nil {
		return EntityOwner{}, err
	}
	return entityProject(db, entityType, entityID)
}

func entityProject(db *sql.DB, entityType, entityID string) (EntityOwner, error) {
	var owner EntityOwner
	query, ok := entityProjectQueries[entityType]
	if !ok {
		return owner, fmt.Errorf("entity type %q does not own a project", entityType)
	}
	var projectID int64
	err := db.QueryRow(query, entityID).Scan(&projectID)
	if errors.Is(err, sql.ErrNoRows) {
		return owner, ErrEntityNotFound
	}
	if err != nil {
		return owner, fmt.Errorf("read project of %s %s: %w", entityType, entityID, err)
	}
	var stored string
	err = db.QueryRow(
		`SELECT name, path FROM projects WHERE id = ?`, projectID,
	).Scan(&owner.Name, &stored)
	if err != nil {
		return owner, fmt.Errorf("read project %d of %s %s: %w", projectID, entityType, entityID, err)
	}
	owner.Root, err = ResolvedProjectPath(stored)
	if err != nil {
		return owner, fmt.Errorf("resolve path of project %s: %w", owner.Name, err)
	}
	return owner, nil
}
