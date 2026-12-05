package events

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"github.com/mikeschinkel/endless/internal/delivery"
	"os"
	"path/filepath"
	"strings"

	"github.com/mikeschinkel/endless/internal/kairos"
	"github.com/mikeschinkel/endless/internal/rating"
	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/schema"
	"github.com/mikeschinkel/endless/internal/taskstatus"
	"github.com/mikeschinkel/endless/internal/tasktype"
	_ "modernc.org/sqlite"
)

// ProjectResult holds the outcome of a projection.
type ProjectResult struct {
	EventsReplayed int
	// EventsSkipped counts the lines a ledger.voided entry named (E-2578):
	// read, matched, and not replayed. Not in EventsReplayed.
	EventsSkipped int
	TasksCreated  int
	TasksUpdated  int
	TasksDeleted  int
	Errors        []string
}

// ProjectToTempDB replays task events into a fresh temporary SQLite database.
// Returns the path to the temp DB and the projection result.
// The caller is responsible for removing the temp DB when done.
func ProjectToTempDB(projectRoot string) (string, *ProjectResult, error) {
	// Read all events
	events, err := ReadAllEvents(projectRoot)
	if err != nil {
		return "", nil, fmt.Errorf("projector: read events: %w", err)
	}

	if len(events) == 0 {
		return "", nil, refusal.NoReport(
			fmt.Sprintf("projector: no events found in %s", projectRoot),
			"Point --project-root at a project that has a .endless/db-ledger, and retry")
	}

	// Create temp DB
	tempDir := filepath.Join(projectRoot, ".endless")
	tempPath := filepath.Join(tempDir, "projection-temp.db")
	os.Remove(tempPath) // clean up any previous temp

	tempDB, err := sql.Open("sqlite", tempPath)
	if err != nil {
		return "", nil, fmt.Errorf("projector: open temp db: %w", err)
	}
	defer tempDB.Close()

	// Initialize schema. The projection database is built the same way every
	// other one is (E-2019) — a replay compared against the real ledger has to
	// be built by the same mechanism or the comparison is about the builder.
	if err := schema.Migrate(tempDB); err != nil {
		os.Remove(tempPath)
		return "", nil, fmt.Errorf("projector: init schema: %w", err)
	}
	if _, err := tempDB.Exec("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;"); err != nil {
		os.Remove(tempPath)
		return "", nil, fmt.Errorf("projector: set pragmas: %w", err)
	}

	// Replay events. A line a ledger.voided entry names never took effect
	// (E-2578), so it is skipped whatever its kind; the voidings are read
	// first because one may follow the lines it voids by any distance.
	result := &ProjectResult{}
	voided := voidedLines(events)
	for _, evt := range events {
		if voided[lineRef{evt.Segment, evt.Offset}] {
			result.EventsSkipped++
			continue
		}
		if err := replayEvent(tempDB, &evt, result); err != nil {
			result.Errors = append(result.Errors, fmt.Sprintf("ts=%s kind=%s: %s", evt.TS, evt.Kind, err))
		}
		result.EventsReplayed++
	}

	return tempPath, result, nil
}

// replayEvent routes one ledger event to its projector.
//
// The kind is resolved through RenamedKinds first (E-2571), so an event under
// a retired spelling reaches the live handler for the kind that replaced it.
// This is the projector's half of the one place a rename is recorded: the
// ledger holds events under every spelling a kind ever had, and without this
// step a renamed kind would fall through to the retired-kind no-op in the
// default branch, replay would stop removing, and a rebuild would resurrect
// every row ever removed. evt.Kind itself is left as the ledger spells it.
func replayEvent(db *sql.DB, evt *Event, result *ProjectResult) error {
	kind := evt.Kind
	if live, renamed := RenamedKinds[kind]; renamed {
		kind = live
	}
	switch kind {
	case KindTaskCreated:
		return replayTaskCreated(db, evt, result)
	case KindTaskImported:
		return replayTaskImported(db, evt, result)
	case KindTaskStatusChanged:
		return replayTaskStatusChanged(db, evt, result)
	case KindTaskFieldsUpdated:
		return replayTaskFieldsUpdated(db, evt, result)
	case KindTaskMoved:
		return replayTaskMoved(db, evt, result)
	case KindTaskRemoved:
		return replayTaskRemoved(db, evt, result)
	case KindTaskLanded:
		return replayTaskLanded(db, evt, result)
	case KindTaskQuestionsAsked:
		return replayTaskQuestionsAsked(db, evt, result)
	case KindTaskQuestionResolved:
		return replayTaskQuestionResolved(db, evt, result)
	case KindTaskPlanItemsChanged:
		return replayTaskPlanItemsChanged(db, evt, result)
	case KindTaskPlanBaselined:
		return replayTaskPlanBaselined(db, evt, result)
	case KindTaskReconciled:
		return replayTaskReconciled(db, evt, result)
	case KindTaskPostLandReconciled:
		return replayTaskPostLandReconciled(db, evt, result)
	case KindTaskDepCreated:
		return replayTaskDepCreated(db, evt, result)
	case KindTaskDepDeleted:
		return replayTaskDepDeleted(db, evt, result)
	case KindEpicStatusDerived:
		return replayEpicStatusDerived(db, evt, result)
	case KindShippedFileWritten:
		return replayShippedFileWritten(db, evt, result)
	case KindDecisionCreated:
		return replayDecisionCreated(db, evt, result)
	case KindDecisionFieldsUpdated:
		return replayDecisionFieldsUpdated(db, evt, result)
	case KindDecisionAccepted:
		return replayDecisionAccepted(db, evt, result)
	case KindDecisionRejected:
		return replayDecisionRejected(db, evt, result)
	case KindDecisionUnaccepted:
		return replayDecisionUnaccepted(db, evt, result)
	case KindDecisionUnrejected:
		return replayDecisionUnrejected(db, evt, result)
	case KindDecisionSuperseded:
		return replayDecisionSuperseded(db, evt, result)
	case KindDecisionObsoleted:
		return replayDecisionObsoleted(db, evt, result)
	case KindDecisionReinstated:
		return replayDecisionReinstated(db, evt, result)
	case KindDecisionRemoved:
		return replayDecisionRemoved(db, evt, result)
	case KindDecisionRelationCreated:
		return replayDecisionRelationCreated(db, evt, result)
	case KindDecisionRelationDeleted:
		return replayDecisionRelationDeleted(db, evt, result)
	case KindLedgerRowChanged:
		return replayLedgerRowChanged(db, evt, result)
	case KindLedgerCorrected:
		// A declared no-op (E-2486): the correction entry explains its change
		// entries, which replay applies on their own. Live and projected rows
		// match because neither path reads it.
		return nil
	case KindLedgerVoided:
		// A declared no-op here (E-2578): its effect is the skip above, taken
		// before replay from every voiding in the ledger at once.
		return nil
	default:
		if RetiredKinds[evt.Kind] {
			// A retired kind is a DECLARED no-op, not an unhandled one (E-2142).
			// Its writer and the tables it wrote are both gone, so there is
			// nothing left to project — but a ledger that predates the
			// retirement still holds it, and replay has to walk past it rather
			// than record an error per occurrence. The case is spelled out here
			// so the next reader sees a decision instead of inferring one from
			// the silence below. A RENAMED kind never lands here: the
			// resolution through RenamedKinds above already sent it on.
			return nil
		}
		// Skip non-task events silently (sessions, notes, etc.)
		return nil
	}
}

// isDecisionID reports whether the given ID already exists in the decisions
// table of the (in-progress) projection. Used by legacy task.* replay
// functions to route updates/removals targeting a legacy decision row to the
// decisions table instead of trying to mutate a non-existent tasks row.
//
// `decisions`, NEVER live_decisions (E-2010). This answers "which table does
// this id live in", which a removed row answers exactly as well as a live one.
// Through the view a legacy event arriving after the removal would read as "not
// a decision" and be misrouted into `tasks`, where that id may well belong to
// an unrelated task.
func isDecisionID(db *sql.DB, id string) bool {
	var n int
	db.QueryRow("SELECT COUNT(*) FROM decisions WHERE id = ?", id).Scan(&n)
	return n > 0
}

func replayTaskCreated(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskCreatedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}

	// Legacy E-1378 routing: pre-extraction, decisions were created as
	// task.created events with type='decision' in the payload. Route them
	// to the decisions table so a fresh replay matches the post-E-1378
	// projection (decisions in decisions, not tasks).
	if p.Type == "decision" {
		return replayLegacyDecisionCreated(db, evt, &p)
	}

	if err := ValidatePhase(p.Phase); err != nil {
		return err
	}

	projectID, err := ensureProject(db, evt.Project)
	if err != nil {
		return err
	}

	taskID := mustParseInt64(evt.Entity.ID)

	// Calculate sort_order
	sortOrder := p.SortOrder
	if p.AfterID != nil {
		var afterSort int
		if err := db.QueryRow("SELECT sort_order FROM tasks WHERE id = ?", *p.AfterID).Scan(&afterSort); err == nil {
			sortOrder = afterSort + 5
		}
	}
	if sortOrder == 0 {
		var maxSort sql.NullInt64
		db.QueryRow("SELECT MAX(sort_order) FROM tasks WHERE project_id = ? AND phase = ?",
			projectID, p.Phase).Scan(&maxSort)
		if maxSort.Valid {
			sortOrder = int(maxSort.Int64) + 10
		} else {
			sortOrder = 10
		}
	}

	// Extract timestamp from kairos for created_at
	ts := kairosToISO(evt.TS)

	// Translate the legacy slug to a type_id. Unknown slugs (e.g. legacy
	// `chore`/`plan`) become NULL — the row still projects, but with no
	// type assigned. E-1548 reclassifies them.
	typeID := projectorTypeID(p.Type, evt.TS)

	complexityID, riskID, err := p.ratingIDs()
	if err != nil {
		return err
	}

	// A task filed at the retired `untriaged` lands where E-1993 put it.
	status := currentStatus(p.Status, strings.TrimSpace(p.PlanText()) != "")

	// E-2664: the executor validated it; a replay takes what it wrote.
	becomesID, err := p.becomesTypeID()
	if err != nil {
		becomesID = nil
	}

	// E-2787: replay tolerates an unknown delivery slug as "inherit".
	deliveryID, err := p.deliveryID()
	if err != nil {
		deliveryID = nil
	}

	_, err = db.Exec(
		`INSERT INTO tasks (id, project_id, phase, title, description, status, type_id, sort_order, parent_id, complexity_id, risk_id, becomes_type_id, no_release, delivery_id, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		taskID, projectID, p.Phase, p.Title, p.Description, status, typeID,
		sortOrder, p.ParentID, complexityID, riskID, becomesID, p.noReleaseColumn(), deliveryID, ts, ts,
	)
	if err != nil {
		return fmt.Errorf("insert task %d: %w", taskID, err)
	}
	// Notes included, which this INSERT once omitted (E-1531): a task filed
	// with notes rebuilt without them.
	if err = writeTaskContent(db, taskID, p.createdContent()); err != nil {
		return err
	}
	result.TasksCreated++
	return nil
}

func replayTaskImported(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskImportedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}
	if err := ValidatePhase(p.Phase); err != nil {
		return err
	}

	projectID, err := ensureProject(db, evt.Project)
	if err != nil {
		return err
	}

	taskID := mustParseInt64(evt.Entity.ID)
	ts := kairosToISO(evt.TS)

	_, err = db.Exec(
		`INSERT INTO tasks (id, project_id, phase, title, description, status, sort_order, parent_id, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, 'unplanned', ?, ?, ?, ?)`,
		taskID, projectID, p.Phase, p.Title, p.Description,
		p.SortOrder, p.ParentID, ts, ts,
	)
	if err != nil {
		return fmt.Errorf("insert imported task %d: %w", taskID, err)
	}
	result.TasksCreated++
	return nil
}

func replayTaskStatusChanged(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskStatusChangedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}

	// Legacy E-1378 routing: status_changed against a row that the projection
	// already routed to the decisions table (was a type='decision' task.created)
	// updates decisions.status with the legacy-mapped vocabulary.
	if isDecisionID(db, evt.Entity.ID) {
		mappedStatus := mapLegacyDecisionStatus(p.NewStatus)
		if _, err := db.Exec(
			"UPDATE decisions SET status = ? WHERE id = ?",
			mappedStatus, evt.Entity.ID,
		); err != nil {
			return fmt.Errorf("decision status change %s: %w", evt.Entity.ID, err)
		}
		return nil
	}

	taskID := evt.Entity.ID
	p.NewStatus = currentStatus(p.NewStatus, taskHasPlan(db, taskID, nil))

	var completedAt *string
	if taskstatus.Has(taskstatus.SetsCompletedAt, p.NewStatus) {
		ts := kairosToISO(evt.TS)
		completedAt = &ts
	}

	// No endless verb sends Cascade since E-2323 removed `task confirm|assume
	// --cascade`; it stays so ledger entries recorded before then still apply.
	if p.Cascade {
		_, err := db.Exec(
			`WITH RECURSIVE tree(id) AS (
				SELECT id FROM tasks WHERE id = ?
				UNION ALL
				SELECT t.id FROM tasks t JOIN tree ON t.parent_id = tree.id
			) UPDATE tasks SET status = ?, completed_at = ?, verified_sha = NULL
			WHERE id IN (SELECT id FROM tree) AND status != ?`,
			taskID, p.NewStatus, completedAt, p.NewStatus,
		)
		if err != nil {
			return err
		}
	} else {
		_, err := db.Exec(
			"UPDATE tasks SET status = ?, completed_at = ?, verified_sha = ? WHERE id = ?",
			p.NewStatus, completedAt, p.verifiedSHA(), taskID,
		)
		if err != nil {
			return err
		}
	}

	if err := writeTaskContent(db, taskID, p.statusChangedContent()); err != nil {
		return err
	}

	result.TasksUpdated++
	return nil
}

func replayTaskFieldsUpdated(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskFieldsUpdatedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}

	if len(p.Fields) == 0 {
		return nil
	}

	// Legacy E-1378 routing: fields_updated against a row that the projection
	// routed to decisions. Only the subset of fields that exist on decisions
	// is applied (title/description/text/notes); task-only fields are silently
	// dropped — they have no meaningful target on a decision row.
	if isDecisionID(db, evt.Entity.ID) {
		var setClauses []string
		var args []any
		for field, value := range p.Fields {
			col, ok := allowedDecisionFields[field]
			if !ok {
				continue // skip task-only fields (phase, type, parent_id, ...)
			}
			setClauses = append(setClauses, col+" = ?")
			args = append(args, value)
		}
		// Legacy status field on decisions maps through the same legacy table.
		if statusRaw, ok := p.Fields["status"]; ok {
			if s, isStr := statusRaw.(string); isStr {
				setClauses = append(setClauses, "status = ?")
				args = append(args, mapLegacyDecisionStatus(s))
			}
		}
		if len(setClauses) == 0 {
			return nil
		}
		args = append(args, evt.Entity.ID)
		query := fmt.Sprintf("UPDATE decisions SET %s WHERE id = ?",
			joinStrings(setClauses, ", "))
		if _, err := db.Exec(query, args...); err != nil {
			return fmt.Errorf("decision fields_updated %s: %w", evt.Entity.ID, err)
		}
		return nil
	}

	taskID := evt.Entity.ID

	if s, ok := p.Fields["status"].(string); ok && s == legacyUntriaged {
		p.Fields["status"] = currentStatus(s, taskHasPlan(db, taskID, p.Fields))
	}

	var setClauses []string
	var args []any

	// The column half of the payload; the content half is contentWrites', the
	// same map the executor reads (E-1531). "prompt" is intentionally absent
	// from both (E-1469 dropped tasks.prompt): historical task.fields_updated
	// events still carry it, and the unknown-field branch below skips them
	// rather than writing to the dropped column on rebuild.
	//
	// The legacy `text` spelling of the plan (E-1000) is part of the content
	// half: 1,128 historical task.fields_updated events carry it and the ledger
	// is immutable by design; dropping them would rebuild those tasks with
	// empty plans, silently, because an absent field is indistinguishable from
	// an empty one.
	//
	// `tier` is absent too (E-1813 dropped tasks.tier): historical events carry
	// it and are skipped, and a tier value is deliberately not mapped onto a
	// rating — nobody ratified one.
	allowedFields := map[string]string{
		"title": "title", "description": "description",
		"phase": "phase",
		"type":  "type_id", "status": "status", "parent_id": "parent_id",
		"becomes": "becomes_type_id",
		// E-2687: `task update --no-release`; a JSON bool, stored 0/1.
		"no_release": "no_release",
		// E-2787: see the executor.
		"delivery":   "delivery_id",
		"pr_url":     "pr_url",
		"waiting_on": "waiting_on",
	}
	for _, a := range rating.Axes() {
		allowedFields[a.Field] = a.Column
	}

	for field, value := range p.Fields {
		col, ok := allowedFields[field]
		if !ok {
			continue
		}
		if field == "delivery" {
			slug, _ := value.(string)
			value = nil
			if d, err := delivery.Parse(slug); err == nil {
				value = int(d)
			}
		}
		if field == "pr_url" || field == "waiting_on" {
			if str, _ := value.(string); str == "" {
				value = nil
			}
		}
		if field == "becomes" {
			slug, _ := value.(string)
			value = nil
			if slug != "" {
				if v, err := becomesColumnValue(slug); err == nil {
					value = v
				}
			}
		}
		if field == "phase" {
			phaseStr, ok := value.(string)
			if !ok {
				return fmt.Errorf("projector: phase field must be string, got %T", value)
			}
			if err := ValidatePhase(phaseStr); err != nil {
				return err
			}
		}
		if field == "type" {
			// Legacy events may carry unauthorized slugs (`plan`, `chore`,
			// etc.). The projector tolerates them by setting type_id NULL;
			// E-1548 reclassifies the affected rows. Non-string values are
			// ignored (history before the slug convention was enforced).
			if typeStr, ok := value.(string); ok {
				value = projectorTypeID(typeStr, evt.TS)
			} else {
				value = nil
			}
		}
		if field == "no_release" {
			flag, ok := value.(bool)
			if !ok {
				return fmt.Errorf("projector: no_release field must be a bool, got %T", value)
			}
			value = 0
			if flag {
				value = 1
			}
		}
		if axis, ok := rating.AxisForField(field); ok {
			v, err := axis.ColumnValue(value)
			if err != nil {
				return fmt.Errorf("projector: %w", err)
			}
			value = v
		}
		setClauses = append(setClauses, col+" = ?")
		args = append(args, value)
	}

	if status, ok := p.Fields["status"]; ok {
		statusStr := fmt.Sprintf("%v", status)
		// Mirrors execTaskFieldsUpdated exactly — projection(ledger) must equal
		// the live DB, so the two read the same groups (E-1891).
		if taskstatus.Has(taskstatus.SetsCompletedAt, statusStr) {
			setClauses = append(setClauses, "completed_at = ?")
			args = append(args, kairosToISO(evt.TS))
		} else {
			setClauses = append(setClauses, "completed_at = NULL")
		}
		if clearsVerifiedSHA(statusStr) {
			setClauses = append(setClauses, "verified_sha = NULL")
		}
	}

	// Mirrors execTaskFieldsUpdated: a non-string content value is a hard
	// error there, and the projection must reach the state the live apply did.
	newStatus, _ := p.Fields["status"].(string)
	writes, err := contentWrites(p.Fields, newStatus)
	if err != nil {
		return err
	}

	if len(setClauses) > 0 {
		args = append(args, taskID)
		query := fmt.Sprintf("UPDATE tasks SET %s WHERE id = ?", joinStrings(setClauses, ", "))
		if _, err := db.Exec(query, args...); err != nil {
			return err
		}
	}
	if err := writeTaskContent(db, taskID, writes); err != nil {
		return err
	}
	result.TasksUpdated++
	return nil
}

func replayTaskMoved(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskMovedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}

	if _, err := db.Exec("UPDATE tasks SET parent_id = ? WHERE id = ?",
		p.NewParentID, evt.Entity.ID); err != nil {
		return err
	}
	result.TasksUpdated++
	return nil
}

func replayTaskRemoved(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskRemovedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}

	// Legacy E-1378 routing: a removal against a row routed to decisions is a
	// DECISION removal, so it goes through removeDecision like every other one
	// (E-2010). Before, it DELETEd and let the FK cascade clear the row's
	// decision_relations; an UPDATE fires no FK action, which is why that
	// cleanup now lives inside removeDecision rather than here.
	if isDecisionID(db, evt.Entity.ID) {
		return removeDecision(db, evt.Entity.ID)
	}

	// ED-1547 (E-1929): replay removal exactly as the executor performs it, by
	// calling the same function. If this path still DELETEd while the executor
	// marked removed = 1, projecting the ledger into a temp database — which
	// verification does — or any future rebuild would re-free every removed id,
	// and reuse would return on a path nobody would think to test. (Rebuilding
	// the live database is refused, E-2062; that is not the path at stake.)
	if _, err := removeTaskTree(db, mustParseInt64(evt.Entity.ID), p.Cascade); err != nil {
		return err
	}
	result.TasksDeleted++
	return nil
}

func replayTaskLanded(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskLandedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}
	taskID := mustParseInt64(evt.Entity.ID)
	var sessionID any
	if evt.Actor.SessionID != "" {
		sessionID = mustParseInt64(evt.Actor.SessionID)
	}
	// base_branch and landed_by_harness (E-2005) are NULL when absent, not "":
	// every event that predates them omits both, and NULL is what "nobody
	// recorded it" means.
	baseBranch := nullIfEmpty(p.BaseBranch)
	ts := kairosToISO(evt.TS)
	_, err := db.Exec(
		`INSERT INTO task_landings
		     (task_id, session_id, base_branch, merge_commit_sha,
		      landed_at, landed_by_harness)
		 VALUES (?, ?, ?, ?, ?, ?)`,
		taskID, sessionID, baseBranch, p.MergeCommitSHA, ts,
		nullIfEmpty(evt.Actor.Harness),
	)
	if err != nil {
		return fmt.Errorf("insert task_landing for task %d: %w", taskID, err)
	}
	return nil
}

// replayTaskDepCreated / replayTaskDepDeleted reproduce the task_deps row
// insert/delete during a full-ledger rebuild. Like the live executors they
// write only the domain row — session_tasks is live-only session state and is
// not rebuilt from the ledger, matching every other task replay handler.
func replayTaskDepCreated(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskDepCreatedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return fmt.Errorf("unmarshal task_dep.created: %w", err)
	}
	if _, err := db.Exec(
		`INSERT INTO task_deps (source_type, source_id, target_type, target_id, dep_type)
		 VALUES ('task', ?, 'task', ?, ?)`,
		p.SourceID, p.TargetID, canonicalDepType(p.DepType),
	); err != nil {
		return fmt.Errorf("insert task_dep: %w", err)
	}
	return nil
}

func replayTaskDepDeleted(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p TaskDepDeletedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return fmt.Errorf("unmarshal task_dep.deleted: %w", err)
	}
	if _, err := db.Exec(
		`DELETE FROM task_deps
		  WHERE source_type = 'task' AND source_id = ?
		    AND target_type = 'task' AND target_id = ? AND dep_type = ?`,
		p.SourceID, p.TargetID, canonicalDepType(p.DepType),
	); err != nil {
		return fmt.Errorf("delete task_dep: %w", err)
	}
	return nil
}

// replayEpicStatusDerived applies a recorded epic.status_derived event (E-1541):
// the epic's status was auto-derived from its children on the live path and the
// derivation was recorded as its own ledger entry. Replay just re-applies that
// status (and completed_at), reproducing the live state without re-running
// derivation — the projector never recomputes (see the E-1541 plan §0). This
// keeps projection(ledger) == live DB so validate-db stays meaningful.
func replayEpicStatusDerived(db *sql.DB, evt *Event, result *ProjectResult) error {
	var p EpicStatusDerivedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return err
	}

	var completedAt *string
	if p.NewStatus == "completed" {
		ts := kairosToISO(evt.TS)
		completedAt = &ts
	}

	if _, err := db.Exec(
		"UPDATE tasks SET status = ?, completed_at = ? WHERE id = ?",
		p.NewStatus, completedAt, evt.Entity.ID,
	); err != nil {
		return fmt.Errorf("epic status derived %s: %w", evt.Entity.ID, err)
	}
	result.TasksUpdated++
	return nil
}

// ensureProject ensures the project exists in the temp DB, inserting a minimal row if needed.
func ensureProject(db *sql.DB, name string) (int64, error) {
	var id int64
	err := db.QueryRow("SELECT id FROM projects WHERE name = ?", name).Scan(&id)
	if err == nil {
		return id, nil
	}

	result, err := db.Exec(
		"INSERT INTO projects (name, slug, path, status, created_at, updated_at) VALUES (?, ?, '', 'active', '', '')",
		name, name,
	)
	if err != nil {
		return 0, fmt.Errorf("ensure project %q: %w", name, err)
	}
	id, _ = result.LastInsertId()
	return id, nil
}

// kairosToISO converts a kairos timestamp string to ISO 8601 for DB storage.
func kairosToISO(ts string) string {
	parsed, err := kairos.Parse(ts)
	if err != nil {
		return ""
	}
	return parsed.Physical().UTC().Format("2006-01-02T15:04:05")
}

// projectorTypeID maps a legacy task-type slug to a task_types.id for
// projector inserts/updates. Unauthorized slugs (e.g. `chore`, `plan`)
// return nil, which inserts NULL — the row replays but with no type.
// E-1548 reclassifies those rows. The live event boundary (executor) is
// strict; only the rebuild path is lenient, because the events ledger
// records history and cannot be rewritten.
//
// E-2664 made `plan` a real type. The early `plan` slugs in the ledger meant
// something else and were never a type — the executor refused `plan` from the
// moment the type enum existed until E-2664 added it — so a `plan` slug on an
// event older than legacyPlanSlugBefore still projects to NULL. Without this a
// rebuild would turn those tasks into plan tasks the live database never held.
func projectorTypeID(slug, ts string) any {
	tt, err := tasktype.Parse(slug)
	if err != nil {
		return nil
	}
	if tt == tasktype.TaskTypePlan && kairosToISO(ts) < legacyPlanSlugBefore {
		return nil
	}
	return int(tt)
}

// legacyPlanSlugBefore is the day E-2664 added the plan type, as kairosToISO
// formats it. Every `plan` slug on an earlier event is a legacy one.
const legacyPlanSlugBefore = "2026-11-19T00:00:00"
