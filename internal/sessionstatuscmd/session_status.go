// Package sessionstatuscmd implements `endless-go session-status`: the read
// command behind the Python `endless session status` (snapshot) and `endless
// session monitor` (live, looping) verbs (E-1465, renamed E-1688). It resolves
// the focal task for the current tmux window, gathers the cross-session
// what's-next rows via monitor.SessionStatusRows, and renders them as a compact,
// width-aware, single-spaced table. The --monitor flag turns the one-shot
// snapshot into the top-like live loop; both share this one renderer.
//
// The Python verbs shell out to this subcommand inheriting the terminal's
// stdout, so width and color are detected here against the real tty. Pin to the
// main DB happens in the endless-go dispatcher (sessions live in main).
package sessionstatuscmd

import (
	"context"
	"fmt"
	"github.com/mikeschinkel/endless/internal/taskstatus"
	"io"
	"os"
	"sort"
	"strconv"
	"strings"

	"github.com/mattn/go-runewidth"
	"golang.org/x/term"

	"github.com/mikeschinkel/endless/internal/faultrow"
	"github.com/mikeschinkel/endless/internal/faults"
	"github.com/mikeschinkel/endless/internal/liveview"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/monitorvis"
	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/sessionmonitorcmd"
	"github.com/mikeschinkel/endless/internal/sessiontaskrelation"
	"github.com/mikeschinkel/endless/internal/taskrow"
)

// fallbackCols is used when the terminal width can't be detected (output not a
// tty, no --cols, no $COLUMNS). Matches the bash prototype's default.
const fallbackCols = 90

// action is the primary classification of a row, in sort-rank order: the
// shared task-row vocabulary (internal/taskrow, E-2156), so `session status` and
// `project status` draw a task with the same glyph. The icon and rank both
// derive from it. Parent and from (spawner) outrank the in-flight/do/plan/etc.
// statuses; ranking on the enum rather than the glyph avoids the bash
// prototype's latent icon-sort bug (it matched '⤴' but rendered '↑').
//
// The local names are kept so this package reads as it always has; the glyphs,
// labels and their history live with the table in taskrow.
type action = taskrow.Action

const (
	actThis     = taskrow.This
	actParent   = taskrow.Parent
	actFrom     = taskrow.From
	actDoing    = taskrow.Doing
	actDo       = taskrow.Do
	actAnswer   = taskrow.Answer
	actReview   = taskrow.Review
	actAct      = taskrow.Act
	actPlan     = taskrow.Plan
	actVerify   = taskrow.Verify
	actRead     = taskrow.Read
	actOrphan   = taskrow.Orphan
	actPostLand = taskrow.PostLand
	actShipped  = taskrow.Shipped
	actUnknown  = taskrow.Unknown
	actDone     = taskrow.Done
)

// hiddenMode selects how the VIEWING session's hidden task rows (E-1914) are
// treated by one render. Hiding is per (session, task) and display-scoped: it
// changes nothing about the task itself, only whether this session's listing
// draws it.
type hiddenMode int

const (
	// hiddenOmit is the default: hidden rows are dropped, and a footer reports
	// how many. The footer is REQUIRED whenever the count is non-zero — a hidden
	// task must never disappear without a trace.
	hiddenOmit hiddenMode = iota
	// hiddenShow (--show-hidden) renders everything, hidden rows marked with ⊘.
	hiddenShow
	// hiddenOnly (--only-hidden) renders the hidden set alone. This is the
	// discovery path for unhiding without already knowing the ids.
	hiddenOnly

	// suppressedShow (--show-suppressed) is OR'd onto any of the three modes
	// above (E-2293). It reveals the rows another present session stewards —
	// SUPPRESSED rather than hidden: the user did not ask for them to go, the
	// stewardship derivation did — each marked with suppressedGlyph.
	suppressedShow hiddenMode = 1 << 4
)

// hidden is the mode's hidden-row half, with suppressedShow masked off.
func (m hiddenMode) hidden() hiddenMode { return m &^ suppressedShow }

// showSuppressed reports whether --show-suppressed is set.
func (m hiddenMode) showSuppressed() bool { return m&suppressedShow != 0 }

// hiddenGlyph marks a hidden row under --show-hidden / --only-hidden. ⊘ (U+2298
// CIRCLED DIVISION SLASH) reads as "suppressed" and measures single-width
// (asserted in TestHiddenGlyphWidth), so the row prefix stays aligned. It occupies
// its own conditional column — present only when a rendered row is hidden — the
// same width-on-demand idiom blockField uses.
const hiddenGlyph = "⊘"

// suppressedGlyph marks a suppressed row under --show-suppressed (E-2293). ⊖
// (U+2296 CIRCLED MINUS) is ⊘'s neighbour in the same block and measures
// single-width, so it shares ⊘'s conditional column: a row is withheld for one
// reason or the other, and the glyph says which.
const suppressedGlyph = "⊖"

// hiddenFooter is the always-printed trace for hidden rows in the default
// mode. It names the flag that reveals them so the listing is self-documenting.
func hiddenFooter(n int) string { return unseenFooter(n, 0) }

// unseenFooter is the trace for every row this frame withheld, reported per
// reason (E-2293): hidden because this session asked, suppressed because
// another present session stewards it. Each names its own flag. "" when
// nothing was withheld. Without the suppressed half an empty board and a
// withheld one looked identical, which is how withheld work went unnoticed.
func unseenFooter(hiddenN, suppressedN int) string {
	var parts []string
	if hiddenN > 0 {
		parts = append(parts, fmt.Sprintf("%d hidden (--show-hidden)", hiddenN))
	}
	if suppressedN > 0 {
		parts = append(parts, fmt.Sprintf("%d suppressed (--show-suppressed)", suppressedN))
	}
	if len(parts) == 0 {
		return ""
	}
	return "… " + strings.Join(parts, " · ")
}

// The redraw cadence and the pane self-sizing rule moved to internal/liveview
// in E-1976, when `project status` became a second view needing both.
// These aliases keep the names this package's tests were written against, and
// keep the two dashboards provably sharing one set of numbers.
const (
	monitorInterval        = liveview.Interval
	monitorPaneSlack       = liveview.PaneSlack
	monitorPaneMinHeight   = liveview.PaneMinHeight
	monitorPaneEmptyHeight = liveview.PaneEmptyHeight
	monitorPanePctOfWindow = liveview.PanePctOfWindow
)

// no-task hints are shown when no focal task resolves. They mirror the tmux
// status line's PaneStatusKind hints (internal/tmuxcmd/status_line.go) so the bar
// and this view agree about "nothing here" instead of the list inventing an
// unrelated task (E-1698). Leading spaces align with the (formerly placeholder)
// list body; unlike the bar's versions these are plain text, not tmux #[...]
// format strings.
const (
	hintClaimBind = "  no task — claim or bind one:  endless task claim <id>  /  endless task bind <id>"
	hintNoSession = "  no Endless session — register it:  endless setup claude-hook"
)

// noTaskHintFor maps the resolved PaneStatusKind to the message the list prints
// when no focal task resolves. PaneStatusClaudeNoSession → register-session (the
// pane runs Claude but has no session row); every other no-task kind — session
// present but unclaimed, or no Endless context at all (including the non-tmux
// case) — → claim/bind.
func noTaskHintFor(kind monitor.PaneStatusKind) string {
	if kind == monitor.PaneStatusClaudeNoSession {
		return hintNoSession
	}
	return hintClaimBind
}

func Run(args []string) {
	fs := refusal.NewFlags("session-status")
	all := fs.Bool("all", false, "include done-work (terminal-status) rows")
	monitorMode := fs.Bool("monitor", false, "live dashboard: redraw every 2s until interrupted (Ctrl-C)")
	tree := fs.Bool("tree", false, "render do/plan tasks as an IDs-only implementation-order tree")
	cols := fs.Int("cols", 0, "terminal width override (0 = auto-detect)")
	taskFlag := fs.Int64("task", 0, "explicit task id (headless: bypasses tmux/session resolution and reads the DB context --db/--db-dir resolved instead of pinning the main DB; intended for tests)")
	fromSession := fs.Int64("from-session", 0, "explicit spawning session id paired with --task (headless: drives the ↩ from row + --tree spawner annotation without tmux resolution; intended for tests)")
	sessionFlag := fs.Int64("session", 0, "explicit viewing session id (headless: bypasses tmux resolution; alone it lists that session's filed/revisited/touched rows — the no-goal view — and alongside --task it names the session whose hides apply; intended for tests)")
	showHidden := fs.Bool("show-hidden", false, "render this session's hidden task rows too, marked "+hiddenGlyph)
	onlyHidden := fs.Bool("only-hidden", false, "render ONLY this session's hidden task rows (the discovery path for unhiding)")
	showSuppressed := fs.Bool("show-suppressed", false, "render rows another live session stewards too, marked "+suppressedGlyph)
	asJSON := fs.Bool("json", false, "emit the row set as JSON instead of the table; every row carries its hidden state")
	graphOnly := fs.Bool("graph", false, "render only the ordering graph (=> blocks, -> should precede, | same relation, <> must not run concurrently)")
	if err := fs.Parse(args); err != nil {
		// No ExitOnHelp: this set was already ContinueOnError, so `-h` has
		// always landed here and exited 2 with the usage block on stderr. The
		// bytes and the status are both left as they were.
		//
		// Text carries flag's own error line and the usage block beneath it,
		// which is exactly what stderr held before this was classified.
		refusal.NoReport(err.Error(), "Fix the flag and retry").
			Command("session-status").Text(fs.Output()).Exit(2)
	}

	// Mutually exclusive by design, not by precedence: "show everything" and
	// "show only the hidden subset" are contradictory requests, and silently
	// picking one would hide the other's rows without saying so.
	if *showHidden && *onlyHidden {
		// NO-REPORT: the Python verb rejects the pair with its own
		// ClickException before it ever reaches here, so the only reader is
		// whoever ran endless-go directly, and the fix is to drop one flag.
		//
		// The summary drops the "session-status: " prefix that Text keeps, for
		// the same reason Verdict strips "endless-go <verb>: ": the verdict
		// already opens with the verb, and printing it twice in the one line
		// whose whole value is density is noise.
		refusal.NoReport(
			"--show-hidden and --only-hidden are mutually exclusive",
			"Pass only one of the two flags and retry",
		).Command("session-status").
			Text("session-status: --show-hidden and --only-hidden are mutually exclusive").
			Exit(2)
	}
	hm := hiddenOmit
	switch {
	case *onlyHidden:
		hm = hiddenOnly
	case *showHidden:
		hm = hiddenShow
	}
	if *showSuppressed {
		hm |= suppressedShow
	}

	// nextAnchor produces the ids this view is pinned to (see anchor). The two
	// headless branches name their focal directly, so their anchor is a constant
	// — there is nothing to wait for. The normal path resolves it from the
	// session's process handle, and the live monitor keeps calling this until a
	// focal task appears (E-1892).
	var nextAnchor func() (anchor, error)
	if *taskFlag > 0 {
		// Headless mode (E-1685 verify harness): the caller names the focal task
		// directly, so there is no live tmux pane / session to resolve — and no
		// reason to force the main DB. Skip PinMainDB so DB() honors whatever
		// context was already resolved in main.go (the self-detected per-worktree
		// whatever --db/--db-dir resolved), which is what lets the verify
		// script exercise the dependents row-set against a seeded sandbox DB.
		// --from-session supplies the spawning session id the live path would read
		// from @endless_spawned_by, so the ↩ from row stays testable headless.
		//
		// --session, when paired with --task, names the VIEWING session — the one
		// whose per-session hides apply (E-1914). It does not change the row set
		// here: focal != 0 keeps gatherRows on the focal-anchored path.
		fixed := anchor{
			focal:           *taskFlag,
			parentSession:   *fromSession,
			emittingSession: *sessionFlag,
			hint:            hintClaimBind,
		}
		nextAnchor = func() (anchor, error) { return fixed, nil }
	} else if *sessionFlag > 0 {
		// Headless no-goal mode (E-1802 verify harness): the caller names the
		// emitting session directly (no live pane to resolve it from), so the
		// no-goal filed/revisited view is exercised against the seeded sandbox
		// DB. Same PinMainDB skip rationale as the --task branch.
		fixed := anchor{emittingSession: *sessionFlag, hint: hintClaimBind}
		nextAnchor = func() (anchor, error) { return fixed, nil }
	} else {
		// Normal path: session/pane state lives in the main DB regardless of cwd
		// (the hook pins its writes there), so pin main before resolving.
		//
		// This view is the ONE surface whose data is machine-scoped rather than
		// project-scoped, so it pins main even inside a self_dev worktree.
		//
		// E-698 briefly skipped the pin in a worktree, reasoning that every other
		// command resolves the sandbox there and one rule beats a per-command
		// exception. That broke the view outright: sessions and tasks are read by a
		// single-database JOIN (monitor.queryTaskForPanes:
		// `FROM sessions s JOIN live_tasks t ON t.id = s.task_id`), so pane
		// resolution IS a task read and cannot be split across two databases. Worse,
		// sandbox task ids are a separate universe — sandboxcmd.seedFromWorktree
		// copies one project row and one session row and NO tasks — so a task id
		// resolved from main means nothing there. The worktree monitor rendered
		// "no task" for every pane.
		//
		// The guard that skip was protecting (candidate job code writing to the main
		// database) belongs on the trigger, not on the DB context: jobs.RunDue
		// suppresses itself when it detects a self_dev worktree pinned to a real DB.
		// That keeps the protection without costing a working dashboard.
		//
		// An explicit --db/--db-dir still wins, matching main.go's hook/tmux
		// pattern (E-1429: a per-invocation flag is trustworthy; the env-driven pin
		// is the fallback). That preserves the seam the verify harnesses drive.
		if !monitor.HasExplicitDBContext() {
			monitor.PinMainDB()
		}
		// process is the session's process handle — today a tmux pane id. The
		// monitor.* lookups below pair it with the current tmux server's uuid to
		// reach a `processes` row (E-1898); a bare pane id is not an identity,
		// since the next server reissues it. The tmux-shaped name stays confined
		// to the helpers that genuinely take a pane (fitPaneToFrame and those
		// lookups).
		process := os.Getenv("TMUX_PANE")
		nextAnchor = func() (anchor, error) { return resolveAnchor(process) }
	}

	// --json is a DATA dump, not a view: it emits every row the query returned,
	// each carrying its own hidden state, and leaves the include/exclude decision
	// to the consumer. It therefore ignores --show-hidden/--only-hidden (which
	// shape a rendering, not a row set) and wins over --tree and --monitor, whose
	// output is a drawn frame. --all still applies — that filters the QUERY.
	if *asJSON {
		a, err := nextAnchor()
		if err != nil {
			statusFailed(err).Exit(1)
		}
		if err := renderJSON(os.Stdout, a, *all); err != nil {
			statusFailed(err).Exit(1)
		}
		return
	}

	// --graph is the ordering graph alone: a single frame, like --tree, and it
	// wins over --monitor for the same reason.
	if *graphOnly {
		a, err := nextAnchor()
		if err != nil {
			statusFailed(err).Exit(1)
		}
		if err := renderGraphOnly(os.Stdout, a, *all, detectCols(*cols), colorEnabled()); err != nil {
			statusFailed(err).Exit(1)
		}
		return
	}

	// --tree is an IDs-only structural view: a single frame, no legend, no monitor
	// loop. It always considers the full do/plan set, so --all/--cols don't apply.
	// --tree wins over --monitor (the live loop only drives the table view), the
	// same way it short-circuited the prototype's watch loop.
	//
	// Per-session hiding does not apply here either, and that is deliberate: the
	// tree is the implementation-order DAG, not a listing. Dropping a node from it
	// because someone found the row noisy would silently misstate what has to
	// happen before what — a structural claim, not a display preference.
	if *tree {
		a, err := nextAnchor()
		if err != nil {
			statusFailed(err).Exit(1)
		}
		rows, err := monitor.SessionStatusRows(a.focal, a.parentSession, true)
		if err != nil {
			statusFailed(err).Exit(1)
		}
		if err := renderTree(os.Stdout, rows, a.focal, a.hint); err != nil {
			statusFailed(err).Exit(1)
		}
		return
	}

	color := colorEnabled()

	// --monitor only makes sense against an interactive terminal (the redraw uses
	// cursor-positioning escapes). When stdout is piped/captured, degrade to a
	// single frame so scripts and pipes don't hang on an endless loop.
	//
	// The loop resolves its own anchor on the first tick rather than being handed
	// one here (E-1892): a monitor launched by `task spawn` starts milliseconds
	// before its session registers, so a resolution failure — or an empty result —
	// at this point must not be final.
	if *monitorMode && term.IsTerminal(int(os.Stdout.Fd())) {
		monitorLoop(newAnchorTracker(nextAnchor), *all, *cols, color, hm)
		return
	}

	// One-shot render: a single frame has no later tick to recover in, so a
	// resolution error is fatal here exactly as it always has been.
	a, err := nextAnchor()
	if err != nil {
		die(err, *cols, color)
	}
	// The row count is the live monitor's pane-fit input (E-1851); a one-shot
	// render has no pane to fit, so it is discarded here.
	if _, err := renderSnapshot(os.Stdout, a, *all, detectCols(*cols), color, hm); err != nil {
		die(err, *cols, color)
	}
}

// die reports a fatal render failure and exits 1 — but prints the fault row
// first (E-1887).
//
// Almost every way this view dies is the database being unreachable, and that
// is precisely when a fault has been recorded that no query can reach: it was
// written to errors.jsonl only, because the database write is the
// thing that failed. The fault row's notice needs only the filesystem, so it is
// the ONE line of this frame that can still be produced, and the line that
// tells a reader reports exist and where they are.
//
// The exit code stays 1: the command did fail, and a caller scripting around it
// must keep seeing that. What changes is that the failure is no longer a dead
// end — before this, the surface whose job is to say something is wrong said
// only that it could not say anything.
func die(err error, cols int, color bool) {
	statusFailed(err).Print()
	faultrow.Render(os.Stdout, detectCols(cols), color, faults.AllProjects)
	os.Exit(1)
}

// statusFailed is this package's ONE classification of a failure on its way to
// stderr — die's line, and the seven one-shot exits in Run that die's fault row
// does not apply to.
//
// From rather than a class chosen here, because the class belongs to whatever
// broke. Almost everything that reaches this funnel is monitor failing to read
// session or task state, and that is Endless broken: the dashboard whose job is
// to say what is going on cannot say anything, nobody can retry their way out
// of it, and the user has to hear about it. From faults exactly those.
//
// The exception is why this is From and not Fault. In headless --task/--session
// mode with no --db inside a self_dev worktree, the error is monitor's E-1429
// DB-context refusal, which names its own fix (pass --db) and is NO-REPORT.
// Deciding "fault" here would overwrite that with a verdict about the
// dashboard, when what happened is that the caller did not say which database.
//
// Text re-applies the "session-status: " prefix every one of these lines has
// always carried, so a person's bytes are unchanged while the verdict — which
// already opens with the verb — stays free of it.
func statusFailed(err error) *refusal.Error {
	return refusal.From(err).Command("session-status").
		Text("session-status: " + err.Error())
}

// anchor is the set of ids the view pins itself to, resolved as ONE unit. The
// three ids are read from the same not-yet-settled state and share a single
// race, which is why they move together (E-1892):
//
//   - focal — the window's claimed task, from the session row the hook writes.
//   - parentSession — from the @endless_spawned_by window option, which
//     spawn-launch writes immediately before its syscall.Exec, i.e. the same
//     instant the session row does not yet exist.
//   - emittingSession — this pane's OWN session, wearing two hats. As the no-goal
//     anchor (E-1802) it is consulted only while focal == 0, so freezing it at a
//     stale 0 would leave that view permanently empty for exactly the sessions it
//     exists to serve. As the VIEWER (E-1914) it is consulted on every path — it
//     is the session whose per-session hides this render honors.
//
// hint is the message rendered when no focal task resolves, mirroring the tmux
// status line's PaneStatusKind so the two surfaces agree (E-1698).
type anchor struct {
	focal           int64
	parentSession   int64
	emittingSession int64
	hint            string
}

// resolveAnchor reads the whole anchor for one process handle through the same
// pane-scoped path the tmux status line uses. Seamed as a package var so tests
// can drive a scripted sequence of results, mirroring the worktreeAnomalies seam
// in this same file.
//
// The zero anchor returned alongside an error is never rendered: the one-shot
// callers exit, and anchorTracker keeps its previous anchor and retries.
var resolveAnchor = func(process string) (anchor, error) {
	focal, kind, err := monitor.ResolveSessionStatusFocal(process)
	if err != nil {
		return anchor{}, err
	}
	a := anchor{
		focal:         focal,
		parentSession: monitor.ResolveSessionStatusParentSession(process),
		hint:          noTaskHintFor(kind),
	}
	// The viewing session is resolved on EVERY path now (E-1914), not only the
	// no-goal one, because per-session task hiding is scoped to whoever is
	// looking: the focal-anchored view needs the viewer id to know which hides
	// apply. Its OTHER job — anchoring the no-goal view (E-1802) on this pane's
	// own session so its filed/revisited work is still listed rather than
	// hidden behind the claim/bind hint — is unchanged.
	//
	// The error is fatal only in the no-goal case, where this id IS the anchor and
	// a failure means there is nothing to render. With a focal task the view stands
	// on its own, so a lookup failure degrades to "no viewer" — which shows every
	// row. That is the right failure mode: a listing that cannot identify its
	// viewer must never suppress rows on some other session's behalf.
	viewer, verr := monitor.ResolveSessionStatusSession(process)
	if verr != nil && a.focal == 0 {
		return anchor{}, verr
	}
	a.emittingSession = viewer
	return a, nil
}

// anchorTracker owns the anchor's lifecycle for the live monitor: re-resolve
// while no focal task has appeared, then freeze forever on the first hit.
//
// Freezing preserves E-1698's anchor-once contract unchanged — once a task is
// anchored the view stays pinned to THIS window's task as other sessions come
// and go. A session that never claims keeps re-resolving every tick, which is
// correct: that is how the view recovers when the user finally claims.
type anchorTracker struct {
	cur     anchor
	resolve func() (anchor, error)
}

func newAnchorTracker(resolve func() (anchor, error)) *anchorTracker {
	return &anchorTracker{cur: anchor{hint: hintClaimBind}, resolve: resolve}
}

// refresh returns the anchor to render this tick. A resolver error while still
// unanchored is NON-FATAL — unlike a render error, which exits — because the
// whole point is to outlast a transient nothing-here-yet: the previous anchor is
// kept and the next tick retries.
func (t *anchorTracker) refresh() anchor {
	if t.cur.focal != 0 {
		return t.cur
	}
	if next, err := t.resolve(); err == nil {
		t.cur = next
	}
	return t.cur
}

// gatherRows returns the rows to render: the focal-anchored what's-next set when
// a goal is claimed (focal != 0), else the emitting session's own filed/
// revisited rows (E-1802) when a session is present but unclaimed. Empty when
// neither resolves — renderTo then prints the claim/bind hint.
//
// Seamed as a package var (like worktreeAnomalies below) so tests can drive
// monitorFrame's resolve→render composition without a DB.
var gatherRows = func(focal, parentSession, emittingSession int64, all bool) ([]monitor.SessionStatusRow, error) {
	if focal != 0 {
		return monitor.SessionStatusRows(focal, parentSession, all)
	}
	if emittingSession != 0 {
		return monitor.SessionStatusRowsForSession(emittingSession, all)
	}
	return nil, nil
}

// renderSnapshot queries the current rows for the anchored focal/parent (or the
// emitting session when no goal is claimed) and renders one frame to w.
// It returns the number of TASK rows rendered — 0 means the frame is the
// no-task hint, which the monitor's pane fit treats differently from a short
// real frame (see paneHeightForFrame).
func renderSnapshot(w io.Writer, a anchor, all bool, cols int, color bool, hm hiddenMode) (int, error) {
	rows, err := gatherRows(a.focal, a.parentSession, a.emittingSession, all)
	if err != nil {
		return 0, err
	}
	// Flat view only: fill each row's Unsettled flag from its worktree's git state
	// so the renderer can mark the landed-vs-worktree delta with ◆ (E-1701). --tree
	// takes a separate path and skips this git cost.
	//
	// One frame, one memo (E-2228): the focal row's anomaly lines read the same
	// worktree status this annotation does, so they share it rather than run
	// git status twice.
	ctx := monitor.WithFrameMemo(context.Background())
	monitor.AnnotateSessionStatusUnsettled(ctx, rows)
	// Layer the VIEWING session's hides on top (E-1914). Annotating rather than
	// filtering in the query keeps the row set viewer-agnostic and leaves the
	// omit/show/only decision entirely to the renderer — which is also what lets
	// --json emit every row with its hidden state attached.
	if err := annotateHidden(rows, a.emittingSession); err != nil {
		return 0, err
	}
	// Layer the VIEWING session's relations on for the display tier (E-1696).
	// Annotated, not queried, for the same reason as the hides — and one more:
	// the focal row set unions EVERY session working the focal task, so a
	// relation taken from the query would report some other session's
	// classification as yours.
	if err := annotateRelation(rows, a.emittingSession); err != nil {
		return 0, err
	}
	// Layer the VIEWING session's focus and the display-time stewardship verdicts
	// on (E-2188). Annotated for the same reason as the two above: both depend
	// on who is looking, and the row set must not.
	if err := annotateStewardship(rows, a.emittingSession, a.focal); err != nil {
		return 0, err
	}
	graph, err := gatherGraph(rows)
	if err != nil {
		return 0, err
	}
	renderFrame(ctx, w, rows, a.focal, a.hint, cols, color, hm, graph)
	return len(rows), nil
}

// renderGraphOnly is `--graph`: the ordering graph alone, for the same session
// and the same rows the table would draw it under. Unlike the inline graph it
// says so when there is nothing to draw, because here the graph is the whole
// answer and an empty screen would read as a failure.
func renderGraphOnly(w io.Writer, a anchor, all bool, cols int, color bool) error {
	rows, err := gatherRows(a.focal, a.parentSession, a.emittingSession, all)
	if err != nil {
		return err
	}
	if err = annotateHidden(rows, a.emittingSession); err != nil {
		return err
	}
	// The graph's starting set is the rows the table draws bright (E-2345), and
	// rowIntensity dims a referenced row, so the relation must be on the rows
	// here exactly as it is under the table.
	if err = annotateRelation(rows, a.emittingSession); err != nil {
		return err
	}
	if err = annotateStewardship(rows, a.emittingSession, a.focal); err != nil {
		return err
	}
	graph, err := gatherGraph(rows)
	if err != nil {
		return err
	}
	if graph.empty() {
		fmt.Fprintln(w, dim("  no ordering relations among this session's tasks", color))
		return nil
	}
	renderGraph(w, graph, cols, color)
	return nil
}

// annotateHidden is the per-session hide source, seamed as a package var (like
// worktreeAnomalies and gatherRows) so the renderer's hide behavior is testable
// without a DB.
var annotateHidden = monitor.AnnotateSessionStatusHidden

// annotateRelation is the per-session relation source, seamed as a package var
// on the same rule as annotateHidden so the tier is testable without a DB.
var annotateRelation = monitor.AnnotateSessionStatusRelation

// annotateStewardship is the focus/stewardship source (E-2188), seamed on the
// same rule as annotateHidden so the renderer's handling is testable without a DB.
var annotateStewardship = monitor.AnnotateSessionStatusStewardship

// monitorFrame produces one live-monitor frame: refresh the anchor, then render
// against it. Split out of monitorLoop so tests can drive the resolve→render
// composition — the whole of what E-1892 changed — without a terminal, a ticker,
// or a signal. monitorLoop keeps only the paint/fit/tick machinery.
//
// It forwards renderSnapshot's task-row count, which is the pane fit's input:
// 0 rows means the no-task hint, held at monitorPaneEmptyHeight rather than
// exact-fitted (E-1851). That count is exactly what changes on the tick a focal
// task finally resolves, so the pane regrows in the same repaint the rows
// appear in.
func monitorFrame(tracker *anchorTracker, w io.Writer, all bool, cols int, color bool, hm hiddenMode) (int, error) {
	a := tracker.refresh()
	return renderSnapshot(w, a, all, cols, color, hm)
}

// monitorLoop redraws the view every monitorInterval until SIGINT/SIGTERM,
// repainting only when the rendered frame changes (so an idle view doesn't
// flicker). It hides the cursor for the duration and restores it on every exit
// path. Width is re-detected each tick so a terminal resize is honored. This is
// the live `session monitor` dashboard; it loops the same snapshot renderer
// `session status` prints once.
//
// On every repaint it also fits its own tmux pane to the frame (E-1851) — the
// monitor knows its row count, `task spawn` cannot, so the pane sizes itself
// instead of being guessed at creation. Best-effort and silent: outside tmux, or
// when tmux refuses (a single-pane window), the view is unchanged.
//
// The anchor is re-resolved by the tracker each tick until a focal task appears
// (E-1892), so a monitor started before its session registers — which is the
// common case under `task spawn`'s layout — recovers instead of showing the
// claim/bind hint forever.
//
// It tags its pane for the duration (E-2194), so `session monitor --restart`
// can find it, and clears the tag on every clean exit — a signal, or a render
// fatal — so a pane that goes back to its shell is no longer a monitor pane. A
// re-exec onto a new install (E-2193) runs no exit path; the new image tags the
// pane again with the same UPID, since a re-exec keeps pid and start time.
func monitorLoop(tracker *anchorTracker, all bool, colsOverride int, color bool, hm hiddenMode) {
	pane := os.Getenv("TMUX_PANE")
	untag := sessionmonitorcmd.Tag(pane)
	defer untag()
	// A typed nil *Gate in the interface would read as a gate; outside tmux
	// there is none.
	var vis liveview.Visibility
	if gate := monitorvis.NewGate(pane); gate != nil {
		vis = gate
	}
	liveview.Loop(liveview.LoopConfig{
		Render: func(w io.Writer, cols int, color bool) (int, error) {
			return monitorFrame(tracker, w, all, cols, color, hm)
		},
		ColsOverride: colsOverride,
		FallbackCols: fallbackCols,
		Color:        color,
		// process is the session's process handle — a tmux pane id today. The
		// view fits this pane to its own frame on every repaint (E-1851).
		Pane:     pane,
		FireJobs: true,
		// Works only while its window is on screen (E-2229).
		Visibility: vis,
		Fatal: func(err error) {
			// die exits the process, so the deferred untag would never run.
			untag()
			// Same reasoning as the one-shot path: the notice is the only part
			// of a frame a dead database still allows (E-1887).
			die(err, colsOverride, color)
		},
	})
}

// frameLines, paneHeightForFrame, fitPaneToFrame and eraseEachLineToEOL moved
// to internal/liveview in E-1976 (`project monitor` fits its pane by the same
// rule). They stay reachable under their original names so this package's tests
// — which are where the rule is pinned — keep exercising the shared code.
func frameLines(frame string) int { return liveview.FrameLines(frame) }

func paneHeightForFrame(lines, rows, windowHeight int) int {
	return liveview.PaneHeightForFrame(lines, rows, windowHeight)
}

func fitPaneToFrame(pane, frame string, cols, rows, fitted int) int {
	return liveview.FitPaneToFrame(pane, frame, cols, rows, fitted)
}

func eraseEachLineToEOL(frame string) string { return liveview.EraseEachLineToEOL(frame) }

// renderTo writes the legend and rows to w. focal==0 (or no rows) prints the
// no-task hint instead of an empty table — a claim/bind message (or a
// register-session message) mirroring the tmux status line, NEVER an unrelated
// task's rows (E-1698).
// worktreeAnomalies is the focal-row anomaly source, seamed as a package var so
// tests can drive the focal expansion with a stubbed anomaly set (a genuinely
// divergent worktree can't be seeded hermetically). Production points at the
// real DB/git-backed monitor.WorktreeAnomalies.
// Its TYPE changed with monitor.WorktreeAnomalies's signature (E-2128): the
// anomaly probes now take a context, so the stub a test substitutes takes one
// too.
var worktreeAnomalies = monitor.WorktreeAnomalies

func renderTo(w io.Writer, rows []monitor.SessionStatusRow, focal int64, noTaskHint string, cols int, color bool, hm hiddenMode) {
	renderFrame(context.Background(), w, rows, focal, noTaskHint, cols, color, hm, orderGraph{})
}

// renderFrame is renderTo with the ordering graph (E-2164), which it draws
// after the hidden-rows footer and before the fault row. renderTo is the
// graph-less form every table-only caller keeps using. ctx carries the frame's
// git memo (monitor.WithFrameMemo) to the focal anomaly probe.
func renderFrame(ctx context.Context, w io.Writer, rows []monitor.SessionStatusRow, focal int64, noTaskHint string, cols int, color bool, hm hiddenMode, graph orderGraph) {
	// Gate on rows, not focal: a session with no claimed goal (focal == 0) still
	// has filed/revisited rows to render (E-1802). Only the truly-empty case —
	// no goal AND no session work — falls through to the claim/bind (or register-
	// session) hint, NEVER an unrelated task's rows (E-1698).
	//
	// Checked BEFORE the hide filter on purpose: "you have nothing here" and "you
	// have work but you hid it" are different situations, and the claim/bind hint
	// would be actively wrong advice for the second.
	if len(rows) == 0 {
		fmt.Fprintln(w, dim(noTaskHint, color))
		faultrow.Render(w, cols, color, faults.AllProjects)
		return
	}

	// Apply the viewing session's hides (E-1914) and the stewardship
	// suppression (E-2293). The counts are what is MISSING from this frame, per
	// reason — a reason whose flag is set withholds nothing and counts nothing.
	rows, hiddenN, suppressedN := applyHiddenMode(rows, hm)
	footer := unseenFooter(hiddenN, suppressedN)

	if len(rows) == 0 {
		// Everything was withheld. The footer is the whole frame — that is
		// exactly the trace the default mode owes the user, so it must not be
		// swallowed by an "empty" shortcut. Under --only-hidden an empty result
		// means the opposite (nothing is hidden), which gets its own hint.
		if hm.hidden() == hiddenOnly {
			fmt.Fprintln(w, dim("  nothing hidden in this session", color))
		} else if footer != "" {
			fmt.Fprintln(w, dim(footer, color))
		}
		faultrow.Render(w, cols, color, faults.AllProjects)
		return
	}

	sortRows(rows)
	fmt.Fprintln(w, dim(buildLegend(rows, cols), color))

	// Block-column width: 0 if nothing is blocked anywhere, 1 if no single row
	// is both blocked and blocking, 2 only when some row needs both glyphs.
	bw := 0
	for _, r := range rows {
		n := 0
		if r.BlockedByN > 0 {
			n++
		}
		if r.BlocksN > 0 {
			n++
		}
		if n > bw {
			bw = n
		}
	}

	// Hidden-column width, on the same width-on-demand rule as the block column:
	// the ⊘ slot exists only when a RENDERED row wears it, so the default view —
	// where hidden rows are omitted outright — is byte-identical to before E-1914.
	hw := 0
	for _, r := range rows {
		if r.Hidden || r.StewardedElsewhere {
			hw = 2
			break
		}
	}

	// Relation-column width, same width-on-demand rule (E-1696): the ⊕/↗/· slot
	// exists only when a RENDERED row carries a mark, so a frame with no touched,
	// spawned (E-2405) or referenced rows is byte-identical to before.
	rw := relationColWidth(rows)

	// Fixed prefix width = "I L NNNNNN P " = 13 cols (icon, type letter, the
	// 6-wide left-justified E-id, phase char, each single-spaced).
	const prefixWidth = 13
	blockSeg := blockSegWidth(bw)
	titleBudget := cols - prefixWidth - blockSeg - hw - rw
	if titleBudget < minTitleBudget {
		titleBudget = minTitleBudget
	}

	for _, r := range rows {
		act := classify(r)
		line := fmt.Sprintf("%s %s%s%s %s ",
			act.Icon(), typeLetter(r.TypeSlug), columnFourMark(r), idField(r, color), phaseChar(r),
		)
		line += hiddenField(r, hw)
		line += relationField(r, rw)
		line += blockField(r, bw)
		// The supersession note is charged to the title's budget, not appended
		// past it: the row must still fit `cols`, and the note is the part that
		// must survive — a title truncated a few glyphs earlier costs nothing,
		// a wrapped row costs the whole table's alignment (E-1956).
		note := statusNotes(r)
		avail := titleBudget - runewidth.StringWidth(note)
		if avail < minTitleBudget {
			avail = minTitleBudget
		}
		line += runewidth.Truncate(collapse(r.Title), avail, "…") + note
		fmt.Fprintln(w, colorize(line, r, color))

		// Focal-row detail: expand the coarse ◆ marker into the specific
		// git/worktree anomalies for the focal worktree (E-1758), the same set
		// `endless worktree check` reports. Silent when there are none — a clean
		// (or merely unlanded) focal worktree adds no lines here.
		//
		// One kind is suppressed HERE (not in the shared core): AnomalyUncommitted.
		// `worktree check` runs at HANDOFF, where a modified tree is a genuine anomaly,
		// so that surface keeps it. `session status` renders CONTINUOUSLY, including
		// on the focal task you are mid-implementation on, where uncommitted user
		// files are the EXPECTED work-in-progress state — a false positive (E-1768).
		// The other kinds (detached HEAD, branch mismatch, prunable) are genuine
		// even mid-work and still surface. The ◆ glyph on the row itself stays
		// (it correctly means unsettled — modified-or-unlanded, E-1701); only this
		// detail line goes.
		if r.IsFocal {
			for _, a := range worktreeAnomalies(ctx, r.ProjectID, r.ID) {
				if a.Kind == monitor.AnomalyUncommitted {
					continue
				}
				fmt.Fprintln(w, dim("      ◆ "+a.Line(), color))
			}
		}
	}

	// The hidden footer sits between the rows and the fault row: it annotates
	// the row set (it says what the table is NOT showing you), while the fault
	// row annotates the machine. Printed whenever anything was suppressed — never
	// conditional on width, color, or row count — because a hidden task that
	// vanishes without a trace is the one failure this feature must not have.
	if footer != "" {
		fmt.Fprintln(w, dim(footer, color))
	}

	// The ordering graph (E-2164) annotates the row set too — which of these
	// to do before which — so it sits with the footer, above the machine-level
	// fault row. Empty means nothing is written: no header, no blank line.
	renderGraph(w, graph, cols, color)

	// Uncleared faults are appended last so they read as an annotation on the
	// view rather than competing with the task rows for attention (E-698).
	//
	// AllProjects, not this session's project (E-1960): `session status` is a
	// machine-wide view — it renders every live session on the box, whatever
	// project each is in — so a fault narrowed to one of them would be the only
	// narrowed thing on the frame. `project status` is where the scoped fault
	// row belongs, and that is what it passes.
	faultrow.Render(w, cols, color, faults.AllProjects)
}

// applyHiddenMode splits rows by the two reasons a row can be withheld — the
// viewing session HID it, or another present session STEWARDS it (SUPPRESSED)
// — and returns the set to render plus how many were withheld for each. It
// never mutates the input slice — --json renders the same annotated rows
// unfiltered.
//
//   - hiddenOmit: drop hidden rows and count them (→ footer).
//   - hiddenShow: keep hidden rows; none are withheld, so the count is 0.
//   - hiddenOnly: keep ONLY hidden rows, whoever stewards them — it is the
//     discovery path for unhiding — and count nothing.
//   - suppressed rows are dropped and counted unless --show-suppressed is set.
//     The count matters as much as the drop: an uncounted suppression made an
//     empty board indistinguishable from a withheld one (E-2293).
//
// A row withheld for both reasons counts once, as hidden: that is the reason
// the user gave. Revealing the hides alone then surfaces it as suppressed.
//
// A hide outranks the FOCUS pointer (E-2293): focus_task_id is the task the
// conversation touched last, not the one the session is on, and hiding a row
// from a session that is not its steward is the user picking the steward. The
// board's own claimed task (IsFocal) is never dropped by a hide; `session hide
// --task` refuses it.
func applyHiddenMode(rows []monitor.SessionStatusRow, hm hiddenMode) (out []monitor.SessionStatusRow, hiddenN, suppressedN int) {
	out = make([]monitor.SessionStatusRow, 0, len(rows))
	for _, r := range rows {
		hidden := r.Hidden && !r.IsFocal
		switch hm.hidden() {
		case hiddenOnly:
			if hidden {
				out = append(out, r)
			}
			continue
		case hiddenOmit:
			if hidden {
				hiddenN++
				continue
			}
		}
		if r.StewardedElsewhere && !hm.showSuppressed() {
			suppressedN++
			continue
		}
		out = append(out, r)
	}
	return out, hiddenN, suppressedN
}

// minTitleBudget is the floor on the columns left for a row's title, applied
// both to the shared budget and again after the supersession note is charged
// against it. Below this a title is all ellipsis and the row says nothing.
const minTitleBudget = 10

// relationNote is the inline '  (<phrase> E-NNN, E-MMM)' suffix a row carries
// beside its status, or "".
//
// The TERMINAL-status gate lives here, once, for every relation that uses this
// shape (E-1956 for `superseded by`, E-1185 for `duplicates`). A terminal status
// is where the row otherwise reads as the end of the story — ⇥ closed on a
// superseded or duplicated task looks abandoned rather than handed on. An open
// task keeps its plain row; the fact is still in `task show`. Gating also means
// the DEFAULT view, which has no terminal rows in it at all, renders exactly as
// it did before any of this existed.
//
// One gate, not one per note: two copies of a display rule are two things that
// can drift, and a third relation added later would have to remember to bring
// its own.
func relationNote(ids []int64, status, phrase string) string {
	if len(ids) == 0 || !isTerminal(status) {
		return ""
	}
	out := make([]string, 0, len(ids))
	for _, id := range ids {
		out = append(out, "E-"+strconv.FormatInt(id, 10))
	}
	return "  (" + phrase + " " + strings.Join(out, ", ") + ")"
}

func supersededByNote(r monitor.SessionStatusRow) string {
	return relationNote(r.SupersededBy, r.Status, "superseded by")
}

func duplicatesNote(r monitor.SessionStatusRow) string {
	return relationNote(r.Duplicates, r.Status, "duplicates")
}

// statusNotes is every inline annotation a row carries. A task can be both
// superseded and a duplicate; the notes compose rather than one winning.
func statusNotes(r monitor.SessionStatusRow) string {
	return supersededByNote(r) + duplicatesNote(r)
}

// hiddenField renders the ⊘/⊖ column for a row to width hw (0 = column absent,
// 2 = glyph + space). Companion to blockField, same width-on-demand contract.
func hiddenField(r monitor.SessionStatusRow, hw int) string {
	if hw == 0 {
		return ""
	}
	switch {
	case r.Hidden:
		return hiddenGlyph + " "
	case r.StewardedElsewhere:
		return suppressedGlyph + " "
	}
	return "  "
}

// legendEntry is one glyph and its label in the legend line.
type legendEntry = taskrow.LegendEntry

// buildLegend returns the dynamic header line: only the glyphs actually present
// in rows, in enum order (actions) then a fixed order (decorations), with NO
// group divider. Rebuilt from the current rows each frame by renderTo, so
// `session status` (one-shot) and `session monitor` (looped) stay byte-identical
// by construction. Because only present glyphs are included there is never any
// absent-glyph padding.
//
// It is fitted to cols (E-2188) rather than left to soft-wrap, because `session
// monitor` sizes its pane to the frame and a wrapped legend used to push the
// last task row out of view:
//
//   - the NORMAL form, `<icon> <label>` joined by two spaces, when it fits;
//   - the COMPACT form, `<icon><label>` joined by one space, when only it fits;
//   - the NORMAL form again, wrapping, when neither fits — if it is going to
//     wrap anyway, the easier-to-read form is the better one to wrap.
//
// Never truncated: cutting the legend off drops the meaning of the glyphs it
// documents. The pane fit counts display rows (liveview.FrameDisplayRows), so a
// wrapped legend still gets every row it needs.
func buildLegend(rows []monitor.SessionStatusRow, cols int) string {
	return taskrow.FitLegend("", legendEntries(rows), cols)
}

// joinLegend renders entries as icon+sep+label, separated by between.
func joinLegend(entries []legendEntry, sep, between string) string {
	return taskrow.JoinLegend(entries, sep, between)
}

// legendEntries is the ordered set of glyphs present in rows.
func legendEntries(rows []monitor.SessionStatusRow) []legendEntry {
	var present [taskrow.Count]bool
	var done, blocked, blocks, unsettled, notStarted, undetermined, hidden, touched, spawned, referenced bool
	var focus, duplicate, spawnable, suppressed bool
	for _, r := range rows {
		present[classify(r)] = true
		if isTerminal(r.Status) {
			done = true
		}
		switch {
		case r.Hidden:
			hidden = true
		case r.StewardedElsewhere:
			suppressed = true
		}
		switch r.Relation {
		case sessiontaskrelation.RelationTouched:
			touched = true
		case sessiontaskrelation.RelationSpawned:
			spawned = true
		case sessiontaskrelation.RelationReferenced:
			referenced = true
		}
		if r.BlockedByN > 0 {
			blocked = true
		}
		if r.BlocksN > 0 {
			blocks = true
		}
		// Column 4 is read through columnFourMark, the function that draws it, so
		// a row whose ◼︎/◫ displaced its unsettled mark documents the glyph it
		// shows and not the one it would have shown.
		switch columnFourMark(r) {
		case focusGlyph:
			focus = true
		case duplicateGlyph:
			duplicate = true
		case spawnableGlyph:
			spawnable = true
		case unsettledGlyph:
			unsettled = true
		case notStartedGlyph:
			notStarted = true
		case undeterminedGlyph:
			undetermined = true
		}
	}
	var parts []legendEntry
	for _, a := range taskrow.Actions() {
		if present[a] {
			parts = append(parts, legendEntry{Icon: a.Icon(), Label: a.Label()})
		}
	}
	// Decorations after the actions, each shown only when a row bears it. ✓ is the
	// phase-column done marker (phaseChar); ⊗/⏸ match blockField; ◆, ⊙ and ~ match
	// unsettledMark (E-1701, E-2107, E-2128) — derived by CALLING it rather than
	// re-deriving the rule, so the legend cannot disagree with the column it
	// documents. ✓ leads the decorations as it marks the task's own state
	// (a focal/parent/from row can be terminal) before the relational/worktree
	// markers.
	if done {
		parts = append(parts, legendEntry{Icon: "✓", Label: "done"})
	}
	if blocked {
		parts = append(parts, legendEntry{Icon: "⊗", Label: "blocked"})
	}
	if blocks {
		parts = append(parts, legendEntry{Icon: "⏸", Label: "blocks"})
	}
	// ◼︎/◫ open column 4's run: when a row wears one, it is the most urgent thing
	// that column says about it (E-2188).
	if focus {
		parts = append(parts, legendEntry{Icon: focusGlyph, Label: "focus"})
	}
	if duplicate {
		parts = append(parts, legendEntry{Icon: duplicateGlyph, Label: "duplicate"})
	}
	if spawnable {
		parts = append(parts, legendEntry{Icon: spawnableGlyph, Label: "unblocked"})
	}
	if unsettled {
		parts = append(parts, legendEntry{Icon: unsettledGlyph, Label: "unsettled"})
	}
	// ⊙ sits beside ◆ because they are two states of the SAME column, and after
	// it because the column reads in descending order of outstanding work: ◆ has
	// some, ⊙ has none yet, a space has none left (E-2107).
	if notStarted {
		parts = append(parts, legendEntry{Icon: notStartedGlyph, Label: "not started"})
	}
	// ~ closes the same column's run, after the three states that are answers,
	// because it is the absence of one (E-2128).
	if undetermined {
		parts = append(parts, legendEntry{Icon: undeterminedGlyph, Label: "not yet determined"})
	}
	// ⊘ comes last: it is the only decoration that describes THIS SESSION's view
	// of the row rather than a property of the task or its worktree, and it can
	// only ever appear under --show-hidden/--only-hidden.
	if hidden {
		parts = append(parts, legendEntry{Icon: hiddenGlyph, Label: "hidden"})
	}
	// ⊖ is ⊘'s sibling: withheld by stewardship rather than by this session,
	// and only ever drawn under --show-suppressed (E-2293).
	if suppressed {
		parts = append(parts, legendEntry{Icon: suppressedGlyph, Label: "suppressed"})
	}
	// ⊕/· join ⊘ in the view-scoped tail: like hidden, they describe how the row
	// entered THIS SESSION's scope rather than anything about the task (E-1696).
	// ↗ before ⊕ before ·, matching the order they rank in (E-2405 put spawned
	// above touched).
	if spawned {
		parts = append(parts, legendEntry{Icon: spawnedGlyph, Label: "spawned"})
	}
	if touched {
		parts = append(parts, legendEntry{Icon: touchedGlyph, Label: "touched"})
	}
	if referenced {
		parts = append(parts, legendEntry{Icon: referencedGlyph, Label: "referenced"})
	}
	return parts
}

// focusGlyph and duplicateGlyph are E-2188's column-4 marks. ◼︎ is U+25FC BLACK
// MEDIUM SQUARE followed by U+FE0E VARIATION SELECTOR-15, which asks for the
// text rather than the emoji presentation — without it some terminals draw a
// double-width emoji and the prefix loses its alignment. ◫ is U+25EB WHITE
// SQUARE WITH VERTICAL BISECTING LINE: a square split in two, for one task on
// two boards. spawnableGlyph is E-2204's: ▷ is U+25B7 WHITE RIGHT-POINTING
// TRIANGLE, the outline of the ▶ do icon — work that has just become doable.
// All measure one column (asserted in TestColumnFourMarkWidths).
const (
	focusGlyph     = "\u25fc\ufe0e"
	duplicateGlyph = "\u25eb"
	spawnableGlyph = "\u25b7"
)

// columnFourMark is the glyph between the type letter and the id. ◫ duplicate,
// ▷ spawnable and ◼︎ focus displace the unsettled mark there (E-2188, E-2204),
// in the order the id highlight uses: duplicate is a warning, spawnable is news,
// focus is orientation. A task can be both focused here and stewarded elsewhere.
//
// The board's claimed-task row is the exception and keeps its unsettled mark:
// it cannot be a duplicate by definition, and when it is the focus the colour
// highlight on its id says so. In plain text the absence of ◼︎ on every other
// row says the same thing.
func columnFourMark(r monitor.SessionStatusRow) string {
	if !r.IsFocal {
		switch {
		case r.DuplicateWork:
			return duplicateGlyph
		case r.Spawnable():
			return spawnableGlyph
		case r.Focused:
			return focusGlyph
		}
	}
	return unsettledMark(r)
}

// ANSI for the id highlight (E-2188). Each is paired with the code that undoes
// ONLY what it set, not with a full reset, so the row's own dim or bold
// (colorize) survives past the id.
//
// The two colour highlights are 256-colour, foreground 232 (near black) on a
// saturated background, with no 16-colour fallback (E-2204): the column-4 glyph
// is already the plain-text fallback. 160 is red, the duplicate warning; 118 is
// green, a task that has just become spawnable.
const (
	ansiInverse      = "\x1b[7m"
	ansiInverseOff   = "\x1b[27m"
	ansiDuplicateID  = "\x1b[38;5;232;48;5;160m"
	ansiSpawnableID  = "\x1b[38;5;232;48;5;118m"
	ansiHighlightOff = "\x1b[39;49m" // default foreground and background
	ansiDimOff       = "\x1b[22m"    // normal intensity: cancels dim (and bold)
)

// idField renders the row's id, padded to its six-column slot. With colour on,
// a duplicate's id is 232 on 160, a spawnable id 232 on 118, and a focused id
// inverse video, in that precedence; the padding stays outside the escapes so
// the slot keeps its width.
//
// A highlight is never faded by its row's dim (E-2204): on a dimmed row the id
// cancels dim before its highlight and restores it after, so the contrast the
// colours were chosen for survives on exactly the rows — in-flight ones — where
// a duplicate tends to appear.
func idField(r monitor.SessionStatusRow, color bool) string {
	id := "E-" + strconv.FormatInt(r.ID, 10)
	pad := ""
	if n := 6 - len(id); n > 0 {
		pad = strings.Repeat(" ", n)
	}
	if !color {
		return id + pad
	}
	var on, off string
	switch {
	case r.DuplicateWork:
		on, off = ansiDuplicateID, ansiHighlightOff
	case r.Spawnable():
		on, off = ansiSpawnableID, ansiHighlightOff
	case r.Focused:
		on, off = ansiInverse, ansiInverseOff
	default:
		return id + pad
	}
	if rowIntensity(r) == intensityDim {
		on, off = ansiDimOff+on, off+ansiDim
	}
	return on + id + off + pad
}

// classify maps a row to its action, applying the status canonicalization from
// the plan: revisit/unplanned/needs_plan → plan;
// verify/unverified → verify; unreviewed → read;
// underway/in_progress → working (→ orphan when not in-flight); ready → do
// REGARDLESS of plan text (ED-1522, confirmed by Mike). Focal/parent/from/
// in-flight decorations take precedence over status; parent (real task-tree
// parent) outranks from (spawner) when a single task is both (E-1694).
func classify(r monitor.SessionStatusRow) action {
	switch {
	case r.IsFocal:
		return actThis
	case r.IsParent:
		return actParent
	case r.IsFrom:
		return actFrom
	case r.InFlight:
		return actDoing
	}
	// Below the decorations, the task's own facts decide, by the rule `project
	// status` shares (taskrow.Classify): ⊡ post-land (E-2444) outranks ⏚ shipped
	// (E-1693, ED-1638), which outranks ⇥ closed (E-1871), which outranks the
	// status switch. A shipped task a live session is on still reads ⟳, because
	// the decorations above win.
	return taskrow.Classify(r.Status, r.TypeSlug, r.Landed, r.Unanswered)
}

func sortRows(rows []monitor.SessionStatusRow) {
	sort.SliceStable(rows, func(i, j int) bool {
		// E-1696, primary key: `referenced` rows sink below EVERYTHING, whatever
		// their status. Flood control — reads are high-volume and would otherwise
		// push real work off the top of the pane. This is the only key that
		// outranks the action classification, and only in the sinking direction.
		ri, rj := isReferenced(rows[i]), isReferenced(rows[j])
		if ri != rj {
			return !ri
		}
		ai, aj := classify(rows[i]), classify(rows[j])
		if ai != aj {
			return ai < aj
		}
		// E-1696, tiebreak only: between equally actionable rows, decided work
		// (claimed/bound/spawned/touched) sorts above incidental work. Deliberately BELOW the action
		// key — a touched task parked in `later` must not jump the row you are
		// actually working.
		if pi, pj := prominence(rows[i]), prominence(rows[j]); pi != pj {
			return pi < pj
		}
		pi, pj := phaseRank(rows[i].Phase), phaseRank(rows[j].Phase)
		if pi != pj {
			return pi < pj
		}
		return rows[i].ID < rows[j].ID
	})
}

func phaseRank(phase string) int {
	switch phase {
	case "urgent":
		return 0
	case "now":
		return 1
	case "next":
		return 2
	case "later":
		return 3
	case "maybe":
		return 4
	default:
		return 5
	}
}

// unsettledGlyph, notStartedGlyph and undeterminedGlyph are the three marked
// states of the unsettledMark column; the fourth is a plain space. ◆ (U+25C6
// BLACK DIAMOND) is E-1701's original. ⊙ (U+2299 CIRCLED DOT OPERATOR) is
// E-2107's addition, chosen for its silhouette: within this column the only
// distinction is circle vs diamond — which ◇ (U+25C7) would not have given. The
// other circled operators — ⊗ blocked, ⏸ blocks, ⊘ hidden, ⊕ touched — all render
// AFTER the id, so position disambiguates them. All measure one column (asserted
// in TestUnsettledMark), like the space they replace.
//
// ~ (U+007E TILDE) is E-2128's, meaning "not yet determined". Three things
// recommend it over every circle-and-diamond variant:
//
//   - `·` was the obvious pick and is WRONG. This package already defines it as
//     referencedGlyph (relation_tier.go) and buildLegend prints it as
//     `· referenced`. In a ROW position disambiguates the two — unsettledMark
//     precedes the id, relationField follows it — but the legend has no position,
//     and a frame holding both states would print `~ not yet determined
//     · referenced` on one line under one glyph. `◌` was the triage action's
//     glyph until E-1993, which is what ruled out the remaining dotted circles.
//   - Being ASCII it is display width 1 BY DEFINITION, which sidesteps the East
//     Asian Ambiguous trap that forced ⊙ to be asserted rather than assumed
//     (E-1765, E-2107). The width test below is still written; it simply cannot
//     fail.
//   - Its silhouette is a horizontal wave, colliding with nothing in a vocabulary
//     of circles, diamonds, arrows and boxes — actions ● ↑ ↩ ⟳ ▶ ¿ ⚑ ⚐ ✎ ☑ ◷ ⏚ ⁇ ⇥ ◌,
//     unsettled ◆ ⊙, phase ✓ ! 1 2 3 ?, hidden ⊘, relation ⊕ ·, block ⊗ ⏸ — and
//     "approximate, unresolved" is the right reading of it.
const (
	unsettledGlyph    = "◆"
	notStartedGlyph   = "⊙"
	undeterminedGlyph = "~"
)

// unsettledMark is the single-column separator between the task-type letter and
// the id. Four states (E-2107, E-2128), together answering "is there work product
// here, and where is it?":
//
//	~   not yet determined — the worktree is clean and nothing has computed
//	    whether its commits reached the base branch (E-2128).
//	◆   work product, still outstanding — the worktree diverges from main:
//	    unlanded commits, or changes made since a land (E-1701).
//	⊙   no work product yet — never spawned, or claimed and still empty.
//	    (space) work product, and all of it landed.
//
// All four are width 1, so the fixed 13-col prefix and its alignment hold in
// every state.
//
// `~` is tested FIRST, ahead of ◆. If the expensive answer has not been computed,
// the row says so rather than reporting a state derived from something else —
// which is ED-1589's rule, and the reason the glyph exists at all: before it, an
// unavailable answer rendered as a blank, byte-identical to a verified-clean
// worktree.
//
// Two refinements keep `~` from swallowing rows whose answer IS known, and both
// fall out of what each probe costs rather than from policy. A task with no
// worktree is KNOWN — there is nothing to land and no git ran. And a DIRTY
// worktree is known to be unsettled, because `git status --porcelain` stays live
// and is visible every tick without the cache. Both are decided in
// monitor.UnsettledDetail.UnsettledKnown, so this column cannot disagree with the
// probe about which rows are eligible. `~` therefore appears on clean worktrees
// during the first job pass after a cold start, and on a machine where nothing
// fires the job — and since the monitor tick is what fires it, that window is
// normally one interval.
//
// The two cases sharing ⊙ — a task nobody picked up, and a task a session is
// sitting on that has produced nothing — are the same fact about the work, and
// this column deliberately does not try to tell them apart: the action icon and
// the status already do.
//
// The ⊙/space split is decided by EVIDENCE that work was produced, and what
// counts as evidence depends on the task type (monitor.HasWorkProduct, E-2199):
//
//   - A code-bearing task (todo, bugfix) has produced work when it has a
//     task_landings row. Unsettled is evidence too, but ◆ is tested first, so
//     by the time this split is reached it is already false.
//   - A findings task (research, brainstorm) is decided by status —
//     taskstatus.Reported. It delivers outcome text, not code, so no landing row
//     is the CORRECT state for it, not a gap.
//   - An epic is decided by its descendants, not by its own status (E-2198).
//     Its status is derived from its children and its own branch is normally
//     empty, so it would wear ⊙ however much its children had landed. For an
//     epic row the data layer rolls ◆ and ~ up from its descendants' worktrees
//     and the ⊙/space split from their statuses
//     (monitor.AnnotateSessionStatusUnsettled), and HasWorkProduct reads the
//     rolled-up answer.
//
// This function still only reads fields off the row; Landed was already there,
// driving the ⏚ action glyph, so the rule adds no read.
//
// History. E-2107 first decided the split by STATUS for every type: it was free
// on the row, and task_landings looked unreliable — E-2087 had measured branches
// whose content is demonstrably on main with no landing row at all. The cost was
// an accepted mis-signal: a task that lands mid-flight and keeps working stays
// `underway`, so it wore ⊙ despite real landed work. The legend labelled ⊙ by
// what it MEANS — "not started" — rather than by the status test, so the
// derivation could be sharpened without the vocabulary changing. E-2199 is that
// sharpening. Measured 2026-09-30: of 760 landings on record, no code-bearing
// task has lacked a landing row since May 2026 (88 gaps in April, 2 in May, 0
// after). E-2087 was measuring the April backlog, which pre-dates the recording
// mechanism.
//
// Accepted consequences:
//
//   - The ~90 finished code-bearing tasks from April 2026 and earlier that have
//     no landing row now read ⊙, though their status says they are finished.
//     Backfilling their landing records from git history is a much larger job
//     with its own task (E-1715); this rule deliberately does not paper over it
//     by falling back to status.
//   - A task that produced work, landed none of it, and had its worktree reaped
//     reads ⊙. Nothing of it survives to render from.
//
// ⊙ must NOT join ◆ in vetoing dim (see colorize): ◆ means "still something to
// do here", ⊙ means the opposite, and a never-started `later` row should still
// read dim.
//
// buildLegend documents whichever of ◆/⊙ a rendered row bears (E-1750 for ◆,
// reversing the 2026-07-01 "◆ stays out of the legend" call). Distinct from
// --tree's leading focal marker — different view, different glyph, no clash.
func unsettledMark(r monitor.SessionStatusRow) string {
	switch {
	case !r.UnsettledKnown:
		return undeterminedGlyph
	case r.Unsettled:
		return unsettledGlyph
	case !r.HasWorkProduct():
		return notStartedGlyph
	default:
		return " "
	}
}

func typeLetter(slug string) string { return taskrow.TypeLetter(slug) }

// phaseChar is the single-column phase indicator: ✓ for done-work (focal/parent
// rows can be terminal), else a per-phase glyph.
func phaseChar(r monitor.SessionStatusRow) string {
	return taskrow.PhaseChar(r.Phase, isTerminal(r.Status))
}

// blockField renders the block column for a row to the chosen total width bw:
// ⊗ when blocked by an open task, ⏸ when it blocks others. Width 0 emits
// nothing; width 1 emits one glyph + a space; width 2 emits both slots + a space.
func blockField(r monitor.SessionStatusRow, bw int) string {
	switch bw {
	case 0:
		return ""
	case 1:
		switch {
		case r.BlockedByN > 0:
			return "⊗ "
		case r.BlocksN > 0:
			return "⏸ "
		default:
			return "  "
		}
	default:
		c1, c2 := " ", " "
		if r.BlockedByN > 0 {
			c1 = "⊗"
		}
		if r.BlocksN > 0 {
			c2 = "⏸"
		}
		return c1 + c2 + " "
	}
}

// displayWidth is the terminal column count of s. Callers measure pre-color
// text (no ANSI escapes), so it's a thin wrapper over runewidth that keeps the
// renderer and its tests agreeing on width.
func displayWidth(s string) int {
	return runewidth.StringWidth(s)
}

func blockSegWidth(bw int) int {
	switch bw {
	case 0:
		return 0
	case 1:
		return 2
	default:
		return 3
	}
}

// isTerminal reports whether a status is a terminus rather than a verb — the
// rows classify() routes to actDone (⇥ closed). Delegated to taskstatus so it
// cannot drift from monitor.IsTerminalTaskStatus, which answers the same
// question for the cwd gate (E-1891).
func isTerminal(status string) bool { return taskrow.IsTerminal(status) }

func detectCols(override int) int { return liveview.DetectCols(override, fallbackCols) }

func colorEnabled() bool { return liveview.ColorEnabled() }

// collapse squeezes internal whitespace runs to single spaces so multi-line or
// padded titles render on one line (matches `endless session list`). Shared with
// `project monitor` via internal/liveview since E-1976.
func collapse(s string) string { return liveview.Collapse(s) }

// ANSI helpers. Phase-by-intensity: urgent bold, later/maybe dim, terminal rows
// dim, everything else normal — except that an unsettled (◆) row is never dimmed
// (E-1707; see colorize). Kept to bold/dim (SGR 1/2) so it reads on any theme
// without color-profile guessing — lipgloss is reserved for the future TUI
// (E-859/E-1622), out of scope here.
const (
	ansiReset = liveview.Reset
	ansiBold  = liveview.Bold
	ansiDim   = liveview.DimSGR
)

// colorize applies the row's intensity. unsettled (◆, E-1701) VETOES every dim
// case: dim reads as "done, nothing to do here", which directly contradicts what
// ◆ means — this worktree still diverges from main and needs a land (E-1707, hit
// live on E-1687, where a `completed` + ◆ row rendered grey and the needed land
// was nearly missed). The veto covers the later/maybe phases as well as the
// terminal case: the failure mode is identical (grey swallows the marker), and a
// uniform "◆ is never dimmed" rule is easier to trust than a per-case carve-out.
// Vetoing dim yields NORMAL weight, not bold — bold stays reserved for `urgent`,
// so ◆ makes a row stop reading as done without also making it shout.
//
// terminal still outranks urgent (unchanged): a done urgent row reads dim, not
// bold, unless it is unsettled.
// hidden joins the dim cases (E-1914): under --show-hidden/--only-hidden a
// suppressed row is present but deliberately demoted, which is exactly what dim
// says. It sits inside the veto, not outside it — an unsettled hidden row still
// renders at normal weight, because "this worktree still needs a land" outranks
// "I asked not to see this" for the same reason it outranks "this is done".
// colorize applies the row's intensity: dim for muted rows, bold for urgent,
// normal otherwise.
//
// It takes the ROW rather than the five flags it used to derive them from
// (E-1696). Adding `referenced` to the dim set would have made a sixth boolean
// in a positional list of five, where every call site is a row anyway and a
// transposed pair is invisible at the call and at the definition.
//
// `referenced` joins the existing dim set rather than getting its own arm, so
// E-1707's unsettled veto covers it on the same terms as every other dim case:
// a diverged worktree always reads at full intensity, whatever put the row here.
//
// The veto keys on r.Unsettled, so `~` does not trigger it and does not need to
// be excluded by name (E-2128): a row whose verdict has not been computed is not
// a row with outstanding work, and a never-started `later` task should still read
// dim while the job catches up. ⊙ is out of the veto for the same reason.
//
// In-flight (⟳) and parent (↑) rows dim too (E-2204): neither is actionable
// from this board — another session is working the one, and the other is the
// frame the board hangs from. The parent dims in every phase, urgent included.
// The board's own task never dims. ☑ verify rows are not in the set: verifying
// is the user's action.
//
// These two are OUTSIDE E-1707's unsettled veto (decided with Mike, E-2204). A
// row being worked almost always wears ◆ — its worktree diverges because it is
// being worked — so under the veto the dim would almost never apply. And the ◆
// is not this board's to act on: landing an in-flight task is its own session's
// job, and the parent is the frame. The ◆ is still drawn, just dimmed.
func colorize(line string, r monitor.SessionStatusRow, enabled bool) string {
	if !enabled {
		return line
	}
	switch rowIntensity(r) {
	case intensityDim:
		return ansiDim + line + ansiReset
	case intensityBold:
		return ansiBold + line + ansiReset
	default:
		return line
	}
}

// intensity is a row's weight, decided once by rowIntensity so colorize and
// idField (which must know whether to lift its highlight out of a dim) cannot
// disagree.
type intensity int

const (
	intensityNormal intensity = iota
	intensityDim
	intensityBold
)

// rowIntensity is colorize's rule, without the escapes. See colorize.
// in_flight and is_parent are never set on the board's own task (the row query
// excludes the focal from both), so the new dims cannot reach it.
func rowIntensity(r monitor.SessionStatusRow) intensity {
	switch {
	case r.InFlight, r.IsParent:
		return intensityDim
	// E-2787: an `awaiting` task waits on someone outside Endless. It is
	// bright while another task depends on it, so a blocked chain stays in
	// view, and dimmed while nothing does: there is nothing to do about it
	// here until they answer.
	case r.Status == taskstatus.Awaiting:
		if r.BlocksN > 0 {
			return intensityBold
		}
		return intensityDim
	case isTerminal(r.Status), r.Hidden, isReferenced(r),
		r.Phase == "later", r.Phase == "maybe":
		if r.Unsettled {
			return intensityNormal
		}
		return intensityDim
	case r.Phase == "urgent":
		return intensityBold
	default:
		return intensityNormal
	}
}

func dim(s string, enabled bool) string { return liveview.Dim(s, enabled) }
