package events

import (
	"database/sql"
	"errors"
	"fmt"

	"github.com/mikeschinkel/endless/internal/refusal"
)

// ValidateSameProjectParent rejects a parent in another project (E-2216). A
// task's children live in its own project; work spanning projects is linked,
// not nested. It matters beyond tidiness: a child's change re-derives its
// parent epic's status, and that epic.status_derived event is written with the
// child's project into the child's ledger — so a parent in another project
// would have its own history recorded in a ledger that is not its own.
//
// Callers pass the project the child is (or will be) in and the effective
// parent the write would produce, the same shape as ValidateNoParentCycle, so
// every writer of tasks.parent_id runs it: task.created, task.imported,
// task.moved and task.fields_updated.
//
// A nil parentID (root task) is always allowed. A parent row that does not
// exist is left to the FK, as ValidateNoParentCycle leaves it.
func ValidateSameProjectParent(db dbQuerier, taskProjectID int64, parentID *int64) error {
	if parentID == nil {
		return nil
	}
	var parentProjectID int64
	var parentProject, taskProject string
	err := db.QueryRow(
		`SELECT t.project_id, p.name FROM tasks t JOIN projects p ON p.id = t.project_id WHERE t.id = ?`,
		*parentID,
	).Scan(&parentProjectID, &parentProject)
	if errors.Is(err, sql.ErrNoRows) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("events: load parent for project check: %w", err)
	}
	if parentProjectID == taskProjectID {
		return nil
	}
	if err := db.QueryRow(`SELECT name FROM projects WHERE id = ?`, taskProjectID).Scan(&taskProject); err != nil {
		return fmt.Errorf("events: load project for parent check: %w", err)
	}
	return refusal.NoReport(
		fmt.Sprintf("events: parent E-%d is in project %s, but this task is in %s; a parent and its children must share a project",
			*parentID, parentProject, taskProject),
		"Choose a parent in the same project, or link the tasks (`endless task link`) instead of nesting them, and retry")
}

// taskProjectID returns the project a task belongs to.
func taskProjectID(db dbQuerier, taskID string) (int64, error) {
	var id int64
	if err := db.QueryRow(`SELECT project_id FROM tasks WHERE id = ?`, taskID).Scan(&id); err != nil {
		return 0, fmt.Errorf("events: load project of task %s: %w", taskID, err)
	}
	return id, nil
}
