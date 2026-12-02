package migrations

import (
	"context"
	"database/sql"
	"fmt"

	"github.com/pressly/goose/v3"
)

// typeProperties is migration 35 (E-2323): a task_types column for every
// property in tasktype.Registry that 00011 and 00019 did not already add.
// tasktype's one table is the source; these columns mirror it so SQL can
// filter on what a type declares instead of on its slug (ED-1623). The values
// come from seeds.sql, which reconciles them on every connect, and
// tasktype.VerifyIntegrity fails closed on drift.
//
// A .go step for 00011's reason: schema.sql already declares the columns, and
// SQLite has no ADD COLUMN IF NOT EXISTS, so each is probed.
//
// No Down: the seed rewrites the type columns on every connect.
func typeProperties() *goose.Migration {
	return goose.NewGoMigration(35, &goose.GoFunc{RunTx: typePropertiesUp}, nil)
}

// typePropertiesColumns are added in this order. SQLite splices each after
// the table's last column, and schema.sql declares them in that same position.
var typePropertiesColumns = []struct{ column, ddl string }{
	{"deliverable", "deliverable TEXT NOT NULL DEFAULT ''"},
	{"isolation", "isolation TEXT NOT NULL DEFAULT ''"},
	{"interaction", "interaction TEXT NOT NULL DEFAULT ''"},
	{"retention", "retention TEXT NOT NULL DEFAULT ''"},
	{"done_signal", "done_signal TEXT NOT NULL DEFAULT ''"},
	{"acceptance", "acceptance TEXT NOT NULL DEFAULT ''"},
	{"lane", "lane TEXT NOT NULL DEFAULT ''"},
	{"plan_target", "plan_target INTEGER NOT NULL DEFAULT 0"},
	{"converts_on_approval", "converts_on_approval INTEGER NOT NULL DEFAULT 0"},
	{"must_itemize", "must_itemize INTEGER NOT NULL DEFAULT 0"},
	{"ships_in_release", "ships_in_release INTEGER NOT NULL DEFAULT 0"},
	{"collects_shipments", "collects_shipments INTEGER NOT NULL DEFAULT 0"},
	{"requires_justification", "requires_justification INTEGER NOT NULL DEFAULT 0"},
	{"framing_field", "framing_field TEXT NOT NULL DEFAULT ''"},
	{"title_verb_category", "title_verb_category TEXT NOT NULL DEFAULT ''"},
	{"title_needs_lead_verb", "title_needs_lead_verb INTEGER NOT NULL DEFAULT 1"},
}

func typePropertiesUp(ctx context.Context, tx *sql.Tx) error {
	for _, c := range typePropertiesColumns {
		present, err := columnExists(ctx, tx, "task_types", c.column)
		if err != nil {
			return err
		}
		if present {
			continue
		}
		if _, err = tx.ExecContext(ctx,
			`ALTER TABLE task_types ADD COLUMN `+c.ddl,
		); err != nil {
			return fmt.Errorf("adding task_types.%s: %w", c.column, err)
		}
	}
	return nil
}
