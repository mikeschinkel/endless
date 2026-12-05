package migrations

import (
	"context"
	"database/sql"
	"fmt"

	"github.com/pressly/goose/v3"
)

// deliveries is migration 36 (E-2787): delivery as its own axis.
//
//   - The deliveries table mirrors internal/delivery's enum (land, pr,
//     upstream, outcome). seeds.sql fills it on every connect and
//     delivery.VerifyIntegrity fails closed on drift.
//   - task_types loses retention, which said only whether a land merges a
//     type's work; that is now the task's delivery. It gains deliveries (the
//     set a type allows) and default_delivery.
//   - tasks gains delivery_id (NULL: inherit the project's default, else the
//     type's), pr_url (the pull request a submission opened) and waiting_on
//     (who an `awaiting` task waits on: forge logins, the role maintainers, or
//     free text, comma-separated).
//
// A .go step for 00003's reason: schema.sql already declares the final shape,
// and SQLite has neither ADD COLUMN IF NOT EXISTS nor DROP COLUMN IF EXISTS,
// so each column is probed.
//
// No Down: the seeds rewrite the mirror tables on every connect, and a ledger
// rebuild recomputes the task columns.
func deliveries() *goose.Migration {
	return goose.NewGoMigration(36, &goose.GoFunc{RunTx: deliveriesUp}, nil)
}

func deliveriesUp(ctx context.Context, tx *sql.Tx) error {
	if _, err := tx.ExecContext(ctx, `CREATE TABLE IF NOT EXISTS deliveries (
    id    INTEGER PRIMARY KEY,
    slug  TEXT UNIQUE NOT NULL,
    label TEXT NOT NULL,
    merges_locally INTEGER NOT NULL DEFAULT 0,
    submits_externally INTEGER NOT NULL DEFAULT 0,
    receiver_uses_endless INTEGER NOT NULL DEFAULT 0,
    settles_as TEXT NOT NULL DEFAULT ''
)`); err != nil {
		return fmt.Errorf("creating deliveries: %w", err)
	}

	present, err := columnExists(ctx, tx, "task_types", "retention")
	if err != nil {
		return err
	}
	if present {
		if _, err = tx.ExecContext(ctx, `ALTER TABLE task_types DROP COLUMN retention`); err != nil {
			return fmt.Errorf("dropping task_types.retention: %w", err)
		}
	}

	adds := []struct{ table, column, ddl string }{
		{"task_types", "deliveries", "deliveries TEXT NOT NULL DEFAULT ''"},
		{"task_types", "default_delivery", "default_delivery TEXT NOT NULL DEFAULT ''"},
		{"tasks", "delivery_id", "delivery_id INTEGER REFERENCES deliveries(id)"},
		{"tasks", "pr_url", "pr_url TEXT"},
		{"tasks", "waiting_on", "waiting_on TEXT"},
	}
	for _, a := range adds {
		present, err = columnExists(ctx, tx, a.table, a.column)
		if err != nil {
			return err
		}
		if present {
			continue
		}
		if _, err = tx.ExecContext(ctx, `ALTER TABLE `+a.table+` ADD COLUMN `+a.ddl); err != nil {
			return fmt.Errorf("adding %s.%s: %w", a.table, a.column, err)
		}
	}
	return nil
}
