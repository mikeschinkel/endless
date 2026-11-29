package migrations

import (
	"context"
	"database/sql"
	"fmt"

	"github.com/pressly/goose/v3"
)

// noRelease is migration 34 (E-2687): tasks.no_release.
//
// A task filed with `task add --no-release` says it changes nothing that ships,
// so it never joins a release — at filing, or later when it is promoted to
// `now`. The flag has to be stored, because the promotion is a separate command
// that cannot see the flag the filing was given. 0 on every other task.
//
// The `release` row of task_types needs no step: seeds.sql reconciles the enum
// mirror on every connect.
//
// A .go step for 00011's reason: schema.sql already declares the column, and
// SQLite has no ADD COLUMN IF NOT EXISTS, so it is probed.
//
// No Down: a ledger rebuild recomputes the column.
func noRelease() *goose.Migration {
	return goose.NewGoMigration(34, &goose.GoFunc{RunTx: noReleaseUp}, nil)
}

func noReleaseUp(ctx context.Context, tx *sql.Tx) error {
	present, err := columnExists(ctx, tx, "tasks", "no_release")
	if err != nil || present {
		return err
	}
	if _, err = tx.ExecContext(ctx,
		`ALTER TABLE tasks ADD COLUMN no_release INTEGER NOT NULL DEFAULT 0`,
	); err != nil {
		return fmt.Errorf("adding tasks.no_release: %w", err)
	}
	return nil
}
