// Session-status event handling (E-1312 / E-1314). Inserts a row into
// the session_statuses table after dedup against the latest row for the
// same session. Renders the row back as markdown for chat display.
//
// E-1314 schema:
// - One `tasks` column carries all task elements; disposition (resolved/
//   pending/blocked/unverified) is derived at render time from each task's
//   status attribute, removing the redundant 4-column shape.
// - `task_id` resolved from sessions at INSERT time; not in
//   payload (Go-side concern).
// - `summary` carries structured `<layer name="..." files="...">purpose
//   </layer>` children that render as a 3-column markdown table.

package events

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"

	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/processkind"
	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/sessionstate"
	"github.com/mikeschinkel/endless/internal/taskstatus"
	"github.com/mikeschinkel/endless/internal/tmuxservers"
)

// sessionIDSentinelPrefix marks a payload `process` field that already
// carries a resolved Endless session id (E-1588). The Python command
// resolves the id via the unified _current_endless_session_id resolver
// (or an explicit --session-id) and sends "__session_id=N" so Go uses
// the id directly instead of re-resolving by tmux pane — which requires
// a pre-existing sessions row at that pane and so breaks on a fresh
// --db sandbox in a worktree.
const sessionIDSentinelPrefix = "__session_id="

// execSessionStatusRecorded handles the KindSessionStatusRecorded event.
// Resolves the session via the payload's `process` identifier, runs a
// dedup check against the latest row for that session, INSERTs if new,
// and returns the rendered markdown either way.
//
// Dedup-skip path: returns ExecuteResult{Skipped: true, Markdown: "..."}
// without inserting. The ledger entry has already been written by the
// caller (per the events-authoritative-first design), so the audit log
// still reflects "this session attempted to record state X at time Y."
func execSessionStatusRecorded(db dbQuerier, evt *Event) (*ExecuteResult, error) {
	var p SessionStatusRecordedPayload
	if err := json.Unmarshal(evt.Payload, &p); err != nil {
		return nil, fmt.Errorf("events: unmarshal session_status.recorded payload: %w", err)
	}

	// E-1588: when the caller already resolved the session id (sentinel
	// "__session_id=N"), validate and use it directly, skipping the
	// pane lookup that needs a pre-existing sessions row at the pane.
	sessionID, ok, err := sessionIDFromSentinel(db, p.Process)
	if err != nil {
		return nil, err
	}
	if !ok {
		// E-1315: do the lookup against the same dbQuerier (the open
		// transaction) instead of monitor.GetLiveSessionByProcess. The
		// public function uses monitor.DB() and tries to acquire a fresh
		// connection from the pool; the sqlite driver's single-connection
		// pool deadlocks because Execute's transaction is already holding it.
		sessionID, err = liveSessionByProcessTx(db, p.Process)
		if err != nil {
			return nil, noLiveSessionForProcess(p.Process, err)
		}
	}

	// E-1314: pull the session's currently bound task at the moment of
	// the status row, so SQL joins to tasks can find this row without an
	// extra subquery against sessions.
	taskID, err := sessionTaskID(db, sessionID)
	if err != nil {
		return nil, fmt.Errorf("events: lookup session task_id: %w", err)
	}

	if dup, err := isDuplicateOfLatest(db, sessionID, &p); err != nil {
		return nil, fmt.Errorf("events: dedup check: %w", err)
	} else if dup {
		return &ExecuteResult{
			Skipped: true,
			Markdown: renderSessionStatusMarkdown(&p) +
				"\n\n_(skipped: identical to latest status for this session)_\n",
		}, nil
	}

	res, err := db.Exec(
		`INSERT INTO session_statuses
		 (session_id, task_id, headline, tasks, decisions,
		  commits, memory, summary, notes)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		sessionID, taskID,
		p.Headline, p.Tasks, p.Decisions, p.Commits, p.Memory, p.Summary, p.Notes,
	)
	if err != nil {
		return nil, fmt.Errorf("events: insert session_status: %w", err)
	}
	rowID, err := res.LastInsertId()
	if err != nil {
		return nil, fmt.Errorf("events: read inserted row id: %w", err)
	}

	return &ExecuteResult{
		SessionStatusID: rowID,
		Markdown:        renderSessionStatusMarkdown(&p),
	}, nil
}

// liveSessionStates is sessionstate.Live rendered for a SQL IN clause — this
// package's own copy of the monitor-side constant, because monitor imports
// nothing from here and the dependency runs one way only.
var liveSessionStates = sessionstate.SQLList(sessionstate.Live)

// sessionIDFromSentinel detects and resolves the "__session_id=N"
// process sentinel (E-1588). When process carries the sentinel it parses
// N, validates the row exists and is live (sessionstate.Live), and returns
// (id, true, nil). Absent the sentinel it returns (0, false, nil) so the
// caller falls through to the tmux-pane lookup. A malformed or
// non-live id returns a clear error.
func sessionIDFromSentinel(db dbQuerier, process string) (int64, bool, error) {
	raw, found := strings.CutPrefix(process, sessionIDSentinelPrefix)
	if !found {
		return 0, false, nil
	}
	id, err := strconv.ParseInt(raw, 10, 64)
	if err != nil {
		return 0, false, refusal.NoReport(
			fmt.Sprintf("events: malformed session id sentinel %q: %s", process, err),
			"Pass a numeric session id and retry",
		).Cause(err)
	}
	var got int64
	err = db.QueryRow(
		`SELECT id FROM sessions WHERE id = ? AND state IN (`+liveSessionStates+`)`,
		id,
	).Scan(&got)
	if err == sql.ErrNoRows {
		// Note this fires after the ledger line is appended and committed, so a
		// retry with the right id leaves the refused event in the ledger.
		return 0, false, refusal.NoReport(
			fmt.Sprintf("events: session id %d is not a live session", id),
			"Pass the current session's id — `endless session id` prints it — and retry")
	}
	if err != nil {
		return 0, false, fmt.Errorf(
			"events: validate session id %d: %w", id, err,
		)
	}
	return got, true, nil
}

// noLiveSessionForProcess is the refusal shared by every executor that resolves
// its session from a process handle: session_status.recorded here, and the two
// session-task membership verbs.
//
// Only reached when the caller sent a raw pane id instead of the __session_id
// sentinel, or when the tmux-server lookup itself failed. Either way the remedy
// is in the caller's hands — run it where the session lives, or name the session
// outright — so nothing about it is the user's to decide.
func noLiveSessionForProcess(process string, err error) error {
	return refusal.NoReport(
		fmt.Sprintf("events: no live session for process %q: %s", process, err),
		"Run this from the live session's own pane, or pass --session N, and retry",
	).Cause(err)
}

// liveSessionByProcessTx is the in-transaction equivalent of
// monitor.GetLiveSessionByProcess (E-1315). Uses the passed dbQuerier
// (the open Execute transaction) so we don't try to acquire a second
// sqlite connection while the first is still locked.
//
// Resolves the pane through `processes` rather than matching a bare string, so
// the answer is scoped to one tmux server (E-1898), under its id or any alias
// of it (E-2428). That server is Endless's task-session server, where every
// session Endless opens runs and where list-live scopes pane ids (E-2519), and
// the pane is matched only when the caller is in it (E-2644): a pane id is
// unique only per server, so a console caller's `%5` names an unrelated task
// pane, and a session on the caller's own server is not one Endless opened.
// Outside it the caller matches nothing, as a caller outside tmux does.
//
// Never the ambient server's identity: that read stamps @server_uuid on
// whichever server the caller is in, the user's default one included.
// The server lookup shells out to tmux, not to the database, so it is safe
// inside the caller's open transaction.
func liveSessionByProcessTx(db dbQuerier, process string) (int64, error) {
	if process == "" || !tmuxservers.InTasksServer() {
		return 0, sql.ErrNoRows
	}
	serverUUID := monitor.TasksServerUUID()
	if serverUUID == "" {
		// No identifiable server: match nothing. Falling back to a bare pane
		// comparison here would reintroduce exactly the cross-server confusion
		// this resolution exists to prevent.
		return 0, sql.ErrNoRows
	}
	var id int64
	err := db.QueryRow(
		`SELECT s.id FROM sessions s
		 JOIN processes p ON p.id = s.process_id
		 WHERE p.kind_id = ?1 AND `+monitor.SameTmuxServerSQL("p.server_uuid", "?2")+`
		   AND p.address = ?3
		   AND s.state IN (`+liveSessionStates+`)
		 ORDER BY s.last_activity DESC LIMIT 1`,
		int(processkind.ProcessKindTmux), serverUUID, process,
	).Scan(&id)
	return id, err
}

// sessionTaskID returns the session's currently bound task id, or
// nil if no task is bound. Wrapped in *int64 so the INSERT can pass it
// straight through to the nullable column.
func sessionTaskID(db dbQuerier, sessionID int64) (*int64, error) {
	var atid *int64
	err := db.QueryRow(
		`SELECT task_id FROM sessions WHERE id = ?`,
		sessionID,
	).Scan(&atid)
	if err != nil {
		return nil, err
	}
	return atid, nil
}

// isDuplicateOfLatest returns true iff the latest row for sessionID has
// every text column byte-equal to the payload's. NULL columns in the
// existing row compare against "" in the payload — they're equivalent
// for the "no content" case.
func isDuplicateOfLatest(db dbQuerier, sessionID int64, p *SessionStatusRecordedPayload) (bool, error) {
	var (
		headline, tasks, decisions, commits, memoryCol, summary, notes *string
	)
	err := db.QueryRow(
		`SELECT headline, tasks, decisions, commits, memory, summary, notes
		 FROM session_statuses
		 WHERE session_id = ?
		 ORDER BY created_at DESC, id DESC
		 LIMIT 1`,
		sessionID,
	).Scan(&headline, &tasks, &decisions, &commits, &memoryCol, &summary, &notes)
	if err != nil {
		// No prior row → not a duplicate.
		return false, nil
	}
	return nullableEq(headline, p.Headline) &&
		nullableEq(tasks, p.Tasks) &&
		nullableEq(decisions, p.Decisions) &&
		nullableEq(commits, p.Commits) &&
		nullableEq(memoryCol, p.Memory) &&
		nullableEq(summary, p.Summary) &&
		nullableEq(notes, p.Notes), nil
}

// nullableEq compares a *string from a nullable column to a non-null
// string from the payload. A NULL column equals "" payload (both mean
// "no content"). Otherwise byte-equal.
func nullableEq(col *string, payload string) bool {
	if col == nil {
		return payload == ""
	}
	return *col == payload
}

// renderSessionStatusMarkdown formats a payload as markdown for chat
// display. Tasks are grouped by status-derived disposition; structured
// sections render as tables; empty sections render `(empty)` so the
// document structure stays visible.
func renderSessionStatusMarkdown(p *SessionStatusRecordedPayload) string {
	var b strings.Builder
	if p.Headline != "" {
		b.WriteString("## Status\n")
		b.WriteString(p.Headline)
		b.WriteString("\n\n")
	}

	renderTasksGrouped(&b, p.Tasks)
	renderDecisions(&b, p.Decisions)
	renderCommits(&b, p.Commits)
	renderMemory(&b, p.Memory)
	renderSummary(&b, p.Summary)

	if p.Notes != "" {
		b.WriteString("## Notes\n")
		b.WriteString(p.Notes)
		b.WriteString("\n")
	}
	return b.String()
}

// renderTasksGrouped walks the flat <task> list and emits 5 sections
// (Resolved / Pending / Unverified / Unlanded / Unreviewed), with each task placed by a
// status→disposition mapping. Sections with no tasks render `(empty)`.
//
// Status → disposition mapping:
//   - resolved:   confirmed, assumed, completed, obsolete, declined
//   - pending:    unplanned, submitted, ready, underway, revisit
//   - unverified: unverified
//   - unlanded:   unlanded — the user's verify passed; only the land is left (E-2262)
//   - unreviewed: unreviewed
//
// The last two are siblings — work its author has finished, waiting on someone
// else — but they ask different questions ("does it work" against "has the
// user read it") and they get one bucket each, named for the status it holds
// (E-2016). Sharing a bucket would have needed a heading that names neither.
//
// There is no Blocked bucket: `blocked` left the status vocabulary in E-2018,
// and blockedness was never a status to bucket on — it is the `blocked_by`
// relation, which this rollup does not read.
//
// An unknown status falls into Pending so it surfaces somewhere rather
// than silently disappearing.
func renderTasksGrouped(b *strings.Builder, body string) {
	body = strings.TrimSpace(body)
	buckets := map[string][]string{
		"Resolved":   nil,
		"Pending":    nil,
		"Unverified": nil,
		"Unlanded":   nil,
		"Landed":     nil,
		"Awaiting":   nil,
		"Unreviewed": nil,
	}
	if body != "" {
		for _, elem := range splitElements(body, "task") {
			_, status, _, _ := parseTaskLine(elem)
			buckets[statusToDisposition(status)] = append(
				buckets[statusToDisposition(status)], elem,
			)
		}
	}
	for _, heading := range []string{"Resolved", "Pending", "Unverified", "Unlanded", "Landed", "Awaiting", "Unreviewed"} {
		b.WriteString("## ")
		b.WriteString(heading)
		b.WriteString("\n")
		elems := buckets[heading]
		if len(elems) == 0 {
			b.WriteString("(empty)\n\n")
			continue
		}
		b.WriteString("| Task | Status | Note |\n|---|---|---|\n")
		for _, elem := range elems {
			id, status, filed, note := parseTaskLine(elem)
			idCell := id
			if filed {
				idCell += " (filed)"
			}
			b.WriteString("| ")
			b.WriteString(idCell)
			b.WriteString(" | ")
			b.WriteString(status)
			b.WriteString(" | ")
			b.WriteString(escapeNewlinesForMarkdown(note))
			b.WriteString(" |\n")
		}
		b.WriteString("\n")
	}
}

// statusToDisposition maps a task status to the bucket the renderer places it
// in. Unknown statuses fall into "Pending" so they surface.
//
// The four buckets partition the vocabulary, and taskstatus asserts that
// (E-1891): a status in none of them would land in Pending by accident rather
// than by decision, which is how the fallthrough would hide an omission.
func statusToDisposition(status string) string {
	switch {
	case taskstatus.Has(taskstatus.Terminal, status):
		return "Resolved"
	case status == taskstatus.Unverified:
		return "Unverified"
	case status == taskstatus.Unlanded:
		return "Unlanded"
	case status == taskstatus.Landed:
		return "Landed"
	case status == taskstatus.Awaiting:
		return "Awaiting"
	case status == taskstatus.Unreviewed:
		return "Unreviewed"
	default:
		return "Pending"
	}
}

// splitElements walks a body containing one or more <tag>...</tag>
// elements (possibly separated by whitespace/newlines) and yields each
// element's complete serialized form. Tolerates internal newlines inside
// element bodies — splits on the closing tag boundary.
func splitElements(body, tag string) []string {
	open := "<" + tag
	close := "</" + tag + ">"
	var out []string
	cursor := 0
	for {
		start := strings.Index(body[cursor:], open)
		if start < 0 {
			break
		}
		start += cursor
		endTag := strings.Index(body[start:], close)
		if endTag < 0 {
			break
		}
		endTag += start + len(close)
		out = append(out, body[start:endTag])
		cursor = endTag
	}
	return out
}

// renderDecisions emits decisions as a bulleted list.
func renderDecisions(b *strings.Builder, body string) {
	b.WriteString("## Decisions\n")
	body = strings.TrimSpace(body)
	if body == "" {
		b.WriteString("(empty)\n\n")
		return
	}
	for _, elem := range splitElements(body, "decision") {
		text := extractElementText(elem, "decision")
		b.WriteString("- ")
		b.WriteString(escapeNewlinesForMarkdown(text))
		b.WriteString("\n")
	}
	b.WriteString("\n")
}

// renderCommits emits a `| SHA | Description |` table.
func renderCommits(b *strings.Builder, body string) {
	b.WriteString("## Commits\n")
	body = strings.TrimSpace(body)
	if body == "" {
		b.WriteString("(empty)\n\n")
		return
	}
	b.WriteString("| SHA | Description |\n|---|---|\n")
	for _, elem := range splitElements(body, "commit") {
		sha := extractAttr(elem, "sha")
		text := extractElementText(elem, "commit")
		b.WriteString("| ")
		b.WriteString(sha)
		b.WriteString(" | ")
		b.WriteString(escapeNewlinesForMarkdown(text))
		b.WriteString(" |\n")
	}
	b.WriteString("\n")
}

// renderMemory emits a `| Path | Summary |` table.
func renderMemory(b *strings.Builder, body string) {
	b.WriteString("## Memory\n")
	body = strings.TrimSpace(body)
	if body == "" {
		b.WriteString("(empty)\n\n")
		return
	}
	b.WriteString("| Path | Summary |\n|---|---|\n")
	for _, elem := range splitElements(body, "entry") {
		path := extractAttr(elem, "path")
		text := extractElementText(elem, "entry")
		b.WriteString("| ")
		b.WriteString(path)
		b.WriteString(" | ")
		b.WriteString(escapeNewlinesForMarkdown(text))
		b.WriteString(" |\n")
	}
	b.WriteString("\n")
}

// renderSummary emits a `| Layer | Files | Purpose |` table from
// <layer name="..." files="...">purpose</layer> children (E-1314).
func renderSummary(b *strings.Builder, body string) {
	b.WriteString("## Summary\n")
	body = strings.TrimSpace(body)
	if body == "" {
		b.WriteString("(empty)\n\n")
		return
	}
	b.WriteString("| Layer | Files | Purpose |\n|---|---|---|\n")
	for _, elem := range splitElements(body, "layer") {
		name := extractAttr(elem, "name")
		files := extractAttr(elem, "files")
		text := extractElementText(elem, "layer")
		b.WriteString("| ")
		b.WriteString(name)
		b.WriteString(" | ")
		b.WriteString(escapeNewlinesForMarkdown(files))
		b.WriteString(" | ")
		b.WriteString(escapeNewlinesForMarkdown(text))
		b.WriteString(" |\n")
	}
	b.WriteString("\n")
}

// parseTaskLine extracts the id, status, filed-bool, and body text from
// a single `<task id=... status=... filed=...>note</task>` line.
func parseTaskLine(line string) (id, status string, filed bool, note string) {
	id = extractAttr(line, "id")
	status = extractAttr(line, "status")
	filed = extractAttr(line, "filed") == "true"
	note = extractElementText(line, "task")
	return
}

// extractAttr returns the value of attr from a single-element XML line.
func extractAttr(line, attr string) string {
	needle := attr + `="`
	idx := strings.Index(line, needle)
	if idx < 0 {
		return ""
	}
	start := idx + len(needle)
	end := strings.Index(line[start:], `"`)
	if end < 0 {
		return ""
	}
	return line[start : start+end]
}

// extractElementText returns the body text of <tag>text</tag>.
func extractElementText(line, tag string) string {
	open := ">"
	openIdx := strings.Index(line, open)
	if openIdx < 0 {
		return ""
	}
	close := "</" + tag + ">"
	closeIdx := strings.LastIndex(line, close)
	if closeIdx < 0 || closeIdx < openIdx {
		return ""
	}
	return line[openIdx+1 : closeIdx]
}

// escapeNewlinesForMarkdown replaces `\n` with `<br>` so multi-line task
// bodies render correctly inside markdown table cells.
func escapeNewlinesForMarkdown(s string) string {
	return strings.ReplaceAll(s, "\n", "<br>")
}
