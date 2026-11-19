package migrations

import (
	"context"
	"database/sql"
	"fmt"

	"github.com/pressly/goose/v3"
)

// planBecomes is migration 33 (E-2664): the schema half of the plan task type.
//
//   - tasks.becomes_type_id — the do type a plan task is planned as. The filer
//     or the planning session proposes it and `task approve` ratifies it and
//     converts the task's type_id to it, the way ratings are proposed at submit
//     and ratified at approve. NULL on every task that is not a plan task, and
//     on a plan task nobody has proposed a type for yet.
//
// The `plan` row of task_types itself needs no step: seeds.sql reconciles the
// enum mirror on every connect.
//
// A .go step for 00011's reason: schema.sql already declares the column, and
// SQLite has no ADD COLUMN IF NOT EXISTS, so it is probed.
//
// No Down: a ledger rebuild recomputes the column.
func planBecomes() *goose.Migration {
	return goose.NewGoMigration(33, &goose.GoFunc{RunTx: planBecomesUp}, nil)
}

func planBecomesUp(ctx context.Context, tx *sql.Tx) error {
	present, err := columnExists(ctx, tx, "tasks", "becomes_type_id")
	if err != nil || present {
		return err
	}
	if _, err = tx.ExecContext(ctx,
		`ALTER TABLE tasks ADD COLUMN becomes_type_id INTEGER REFERENCES task_types(id)`,
	); err != nil {
		return fmt.Errorf("adding tasks.becomes_type_id: %w", err)
	}
	return nil
}
