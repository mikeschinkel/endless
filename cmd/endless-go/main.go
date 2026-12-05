// Command endless-go is the single Go binary for endless's former
// per-binary tools, collapsed into one dispatcher with a subcommand each
// (E-1367).
//
// Subcommand layout — preserves the inner verbs each former binary
// already parsed:
//
//	endless-go event         emit|validate-db|rebuild-db|migrate|upgrade|backup|reap-worktrees
//	endless-go correct       (user-only: change or annotate a ledger-tracked row with a recorded reason, E-2486)
//	endless-go hook          prompt|claude|codex
//	endless-go sandbox       seed|reset|claude-settings-repair
//	endless-go tmux          apply|status-line|active-id|show-menu
//	endless-go session-query list-live|task-plan|resume-target
//	endless-go worktree      in-use|ledger-orphans  (the shared "is this worktree
//	                         still in use" guard; and which of a branch's ledger
//	                         commits the base branch provably already holds)
//	endless-go session-status  (renders the per-session status view; --monitor loops it)
//	endless-go project-status  (renders the project status view; --monitor loops it)
//	endless-go project-window  (creates the dedicated two-pane tmux session behind `project monitor --tmux`)
//	endless-go spawn-window  (the multiplexer seam: creates the tmux window that launches Claude on a task)
//	endless-go spawn-layout  (the pane layout around an existing Claude pane — resume and claim reach it too)
//	endless-go spawn-launch  (internal: sets @endless_* window options, then execs claude inside the window)
//	endless-go template      render
//	endless-go markdown      render
//	endless-go task-status   groups|get|has|sql-list|rank|label|glyph  (the status vocabulary; no DB)
//	endless-go task-type     slugs|properties|get|has|with|sql-list  (what each task type declares; no DB)
//	endless-go delivery      slugs|properties|get|with  (what each delivery declares; no DB)
//	endless-go pr            rows|status|task|view|create  (pull requests across projects; gh)
//	endless-go task-content  names  (the task content-kind vocabulary; no DB)
//	endless-go session-state groups|get|has|sql-list|rank|label|glyph  (the session state vocabulary; no DB)
//	endless-go jobs          list|run|retry   (E-698 fire-once background job runner)
//	endless-go errors        show|clear|codes (E-698 machine-local fault record)
//	endless-go settings      list|migrate     (E-2284 registered config keys)
//	endless-go monitor-wake  (run by tmux hooks: signal live monitors whose visibility changed, E-2229)
//	endless-go gomod         next-version|floors|release-check  (Go module release checks for any repo, E-2445; no DB)
//
// Per-subcommand DB-context contract (must run BEFORE the subcommand
// body):
//
//   - hook → ENDLESS_NO_HOOKS=true short-circuit (E-1470), then PinMainDB (E-1450/E-1429).
//   - tmux → PinMainDB (E-1429).
//   - session-status → PinMainDB on its normal path (it reads the live sessions
//     table, which hook writes pin to main regardless of cwd), but with --task
//     (headless/tests) it skips the pin and reads whatever --db/--db-dir
//     resolved; the decision lives in sessionstatuscmd.Run (E-1685).
//   - project-status, project-window → the same rule and the same reason, for
//     the same single-database join; the headless escape is --project-id and the
//     decision lives in projectstatuscmd.resolveProject (E-1976).
//   - event, correct, session-query, worktree, pr → ConsumeDBFlags (E-1429/E-1668), and
//     nothing else: inside a self-dev worktree they are REFUSED without a flag.
//   - sandbox → no DB-context init (sandbox seed resolves the main database it
//     reads and the sandbox it writes itself).
//
// The ENDLESS_NO_HOOKS gate is scoped to the `hook` subcommand only —
// it must not bleed into other subcommands.
package main

import (
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"

	"github.com/mikeschinkel/go-cfgstore"
	_ "modernc.org/sqlite"

	"github.com/mikeschinkel/endless/internal/claimhandoffcmd"
	"github.com/mikeschinkel/endless/internal/correctcmd"
	"github.com/mikeschinkel/endless/internal/deliverycmd"
	"github.com/mikeschinkel/endless/internal/errorscmd"
	"github.com/mikeschinkel/endless/internal/eventcmd"
	"github.com/mikeschinkel/endless/internal/events"
	"github.com/mikeschinkel/endless/internal/faults"
	"github.com/mikeschinkel/endless/internal/gomodcmd"
	"github.com/mikeschinkel/endless/internal/hookcmd"
	"github.com/mikeschinkel/endless/internal/jobs"
	"github.com/mikeschinkel/endless/internal/jobscmd"
	"github.com/mikeschinkel/endless/internal/markdowncmd"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/monitorvis"
	"github.com/mikeschinkel/endless/internal/outages"
	"github.com/mikeschinkel/endless/internal/outputstylecmd"
	"github.com/mikeschinkel/endless/internal/prcmd"
	"github.com/mikeschinkel/endless/internal/projectcmd"
	"github.com/mikeschinkel/endless/internal/projectstatuscmd"
	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/resumewindowscmd"
	"github.com/mikeschinkel/endless/internal/sandboxcmd"
	"github.com/mikeschinkel/endless/internal/sessionmonitorcmd"
	"github.com/mikeschinkel/endless/internal/sessionmsg"
	"github.com/mikeschinkel/endless/internal/sessionprimecmd"
	"github.com/mikeschinkel/endless/internal/sessionquerycmd"
	"github.com/mikeschinkel/endless/internal/sessionstatecmd"
	"github.com/mikeschinkel/endless/internal/sessionstatuscmd"
	"github.com/mikeschinkel/endless/internal/settings"
	"github.com/mikeschinkel/endless/internal/settingscmd"
	"github.com/mikeschinkel/endless/internal/shippedcmd"
	"github.com/mikeschinkel/endless/internal/spawnlaunchcmd"
	"github.com/mikeschinkel/endless/internal/taskcontentcmd"
	"github.com/mikeschinkel/endless/internal/taskstatuscmd"
	"github.com/mikeschinkel/endless/internal/tasktypecmd"
	"github.com/mikeschinkel/endless/internal/templatecmd"
	"github.com/mikeschinkel/endless/internal/tmuxcmd"
	"github.com/mikeschinkel/endless/internal/worktreecmd"

	// Job registrations (E-698). Imported for side effect only: each package's
	// init() adds itself to the jobs registry. This is the ONE place the
	// registry is populated, so both triggers in this binary — `jobs run` and
	// the session monitor's per-refresh RunDue — see the same set.
	_ "github.com/mikeschinkel/endless/internal/autospawnjob"
	_ "github.com/mikeschinkel/endless/internal/backupjob"
	_ "github.com/mikeschinkel/endless/internal/docsweep"
	_ "github.com/mikeschinkel/endless/internal/mainsyncjob"
	_ "github.com/mikeschinkel/endless/internal/minimizerjob"
	_ "github.com/mikeschinkel/endless/internal/outagejob"
	_ "github.com/mikeschinkel/endless/internal/pathsjob"
	_ "github.com/mikeschinkel/endless/internal/raterjob"
	_ "github.com/mikeschinkel/endless/internal/releases"
	_ "github.com/mikeschinkel/endless/internal/triagejob"
	_ "github.com/mikeschinkel/endless/internal/unlandedjob"

	// Settings registrations with no job: imported for their init() alone.
	_ "github.com/mikeschinkel/endless/internal/githooks"
	"github.com/mikeschinkel/endless/internal/verifycmd"
)

func main() {
	// go-cfgstore refuses to run without a package-global logger and PANICS in
	// EnsureLogger rather than degrading. Set it first, before anything can reach
	// config.Load.
	//
	// This is not new surface for E-1976, it is a latent gap that task made
	// reachable. Nothing set the logger, and the three config.Load call sites
	// (monitor.GetTrackingMode, monitor.IsCheckEnabled, and now `project status`'s
	// tmux.session_name lookup) survived only because ~/.config/endless/config.json
	// happens to exist on a developed machine: cfgstore reaches the logger on the
	// path where it CREATES a missing config, so a fresh install — or any run
	// under a temp HOME, which is exactly what the verify runner builds — panics.
	//
	// Warn level to the LOG FILE, not to stderr. What cfgstore logs is a config
	// file it could not close — real, worth keeping, and not something anybody
	// asked this command for. On stderr it landed in the same stream as
	// classified refusals, for every subcommand of this binary, where an agent
	// reads it as output of the command it just ran. See internal/refusal's
	// logging.go: a log line a user needs to see is not a log line.
	cfgstore.SetLogger(slog.New(refusal.SlogHandler(
		monitor.ConfigDir(), cfgstoreLogFile, slog.LevelWarn)))

	// E-1429/E-1668: consume this binary's DB-context flags — --db main|sandbox,
	// or the --db-dir escape — scanning os.Args wherever they appear, stripping
	// them, and resolving the config dir. Must run BEFORE reading os.Args[1] so
	// the subcommand is identified after the flags have been removed — otherwise
	// `endless-go --db main event emit ...` would mistake "--db" for the
	// subcommand. Safe to always call: absent flags are a no-op, and for
	// hook/tmux the PinMainDB override below still wins via dbPathOverride.
	//
	// E-1368's cwd self-detect used to follow this line and is deliberately
	// gone (E-1668). It satisfied the E-1429 gate without anyone having chosen,
	// which is how `endless-go session-query list-live --project-root <main>`,
	// run from a worktree with main's binary, answered from the worktree's
	// sandbox and said nothing. Detection may decide where to LOOK; only a flag
	// decides that you may OPEN it.
	// The class rides on the error. ConsumeDBFlags raises a NO-REPORT for every
	// flag-shape mistake — a missing value, both spellings at once, an unknown
	// --db — and a fault when the machine cannot resolve home or cwd. Deciding
	// that HERE would mean matching on message text; deciding it there costs
	// nothing, because the branch that knows is the branch that failed.
	if err := monitor.ConsumeDBFlags(); err != nil {
		refusal.From(err).Command("endless-go").Exit(2)
	}

	// E-2284/E-2283: validate and freeze the registries every init() filled.
	// Registration cannot fail; this is where a bad registration is caught, and
	// it stops every subcommand, not only the ones that read a registry. A Go
	// test (TestInitialize) makes that a development-time failure.
	if err := initialize(); err != nil {
		refusal.From(err).Command("endless-go").Exit(2)
	}

	if len(os.Args) < 2 {
		refusal.NoReport(
			"endless-go: no subcommand given",
			"Re-run with a subcommand from the printed list",
		).Command("endless-go").Text(usageText()).Exit(2)
	}
	sub := os.Args[1]
	rest := os.Args[2:]

	switch sub {
	case "-h", "--help", "help":
		fmt.Fprint(os.Stdout, usageText())
		return
	}

	// E-1470: ENDLESS_NO_HOOKS short-circuit. Scoped to `hook` only —
	// internal headless `claude -p` calls (the verb-check) set this
	// env var to suppress hook side effects (session registration,
	// activity, pane-collision). Must run BEFORE PinMainDB and before
	// any DB work.
	if sub == "hook" && os.Getenv("ENDLESS_NO_HOOKS") == "true" {
		return
	}

	// E-1450/E-1429: PinMainDB for surfaces whose writes are real-world
	// activity in the main database regardless of cwd (hook-fired writes, tmux pane/task status). Pin pins the DB to main
	// unconditionally and satisfies the worktree gate via dbPathOverride.
	// Other subcommands stay on whatever --db/--db-dir (or absence of one)
	// ConsumeDBFlags already established above.
	switch sub {
	case "hook", "tmux", "session-prime", "monitor-wake":
		// An explicit --db/--db-dir wins over the main pin (E-1429: a
		// per-invocation flag is trustworthy; the env-driven pin is the
		// fallback). Production invokers of these binaries never pass one,
		// so the pin still applies for real hook/tmux traffic; only tests
		// and sandbox tooling flip this.
		//
		// `errors` MUST NOT be added here (tried and reverted under E-1950).
		// These two are machine-invoked: a hook fires, tmux redraws. Nobody
		// types them, so pinning main cannot surprise anyone. `errors` is
		// typed by a human — and pinning it made `endless errors clear`, run
		// from a worktree with no --db, silently dismiss incidents in the
		// REAL record. PinMainDB satisfies
		// dbContextExplicit(), so adding a user-facing verb here does not just
		// choose a database: it switches off the E-1429 gate for that verb.
		// The coherence problem that motivated it is solved by REQUIRING --db
		// (see errors_cmd in cli.py), not by choosing a database on the user's
		// behalf.
		//
		// `session-prime` (E-1994) is typed, but by a session about ITSELF, and
		// it writes the one row that session's own hooks write — which are
		// pinned here. Pinning it is coherence with `hook`, not a choice made on
		// anyone's behalf: a primed state written to a sandbox would never be
		// read by the hook that clears it.
		//
		// `monitor-wake` (E-2229) is machine-invoked like `tmux`: a tmux hook
		// runs it on every window switch, and the only thing it writes is a
		// fault, which belongs where the monitors it serves record theirs.
		if !monitor.HasExplicitDBContext() {
			monitor.PinMainDB()
		}
	}
	// E-698: wire the fault recorder. faults imports nothing from the rest of
	// Endless — a dependency on monitor there would become an import cycle the
	// moment monitor itself reports a fault (E-1884) — so the DB accessor, the
	// detail-log directory and the project resolver are injected here, once, for
	// every subcommand. It must run AFTER the DB-context resolution above so a
	// fault raised in a self-dev worktree lands in that worktree's sandbox rather
	// than the main database. All three funcs are stored, not called, so this
	// costs nothing in a process that never records a fault.
	//
	// monitor.FaultDB rather than monitor.DB (E-2020): when the connect refuses a
	// database on schema grounds after opening it — a database ahead of this
	// binary, every hook's situation during a land — the fault writer still gets
	// that connection, so the refusal lands as one deduplicated incident.
	faults.Bind(monitor.FaultDB, func() string {
		return filepath.Join(monitor.ConfigDir(), "log")
	}, resolveFaultProject, resolveFaultRaiser)

	// E-2589: the outage store reads and writes the same database the fault
	// store does. Stored, not called, like faults.Bind.
	outages.Bind(monitor.DB)

	// session-status pins main itself, but only on its normal tmux-resolved path;
	// with --task (headless/tests) it deliberately reads the resolved sandbox
	// context instead, so the decision lives inside sessionstatuscmd.Run (E-1685).
	// project-status/project-window do the same, keyed off --project-id (E-1976).

	switch sub {
	case "event":
		eventcmd.Run(rest)
	case "correct":
		correctcmd.Run(rest)
	case "hook":
		hookcmd.Run(rest)
	case "sandbox":
		sandboxcmd.Run(rest)
	case "tmux":
		tmuxcmd.Run(rest)
	case "session-query":
		sessionquerycmd.Run(rest)
	case "resume-windows":
		resumewindowscmd.Run(rest)
	case "worktree":
		worktreecmd.Run(rest)
	case "session-status":
		sessionstatuscmd.Run(rest)
	case "session-monitor":
		sessionmonitorcmd.Run(rest)
	case "project":
		projectcmd.Run(rest)
	case "shipped":
		shippedcmd.Run(rest)
	case "project-status", "project-window":
		projectstatuscmd.Run(sub, rest)
	case "spawn-window", "spawn-layout", "spawn-launch":
		spawnlaunchcmd.Run(sub, rest)
	case "template":
		templatecmd.Run(rest)
	case "claim-handoff":
		claimhandoffcmd.Run(rest)
	case "session-send":
		sessionmsg.Run(rest)
	case "outputstyle":
		outputstylecmd.Run(rest)
	case "markdown":
		markdowncmd.Run(rest)
	case "task-status":
		taskstatuscmd.Run(rest)
	case "task-type":
		tasktypecmd.Run(rest)
	case "delivery":
		deliverycmd.Run(rest)
	case "pr":
		prcmd.Run(rest)
	case "task-content":
		taskcontentcmd.Run(rest)
	case "session-state":
		sessionstatecmd.Run(rest)
	case "session-prime":
		sessionprimecmd.Run(rest)
	case "verify":
		verifycmd.Run(rest)
	case "jobs":
		jobscmd.Run(rest)
	case "errors":
		errorscmd.Run(rest)
	case "settings":
		settingscmd.Run(rest)
	case "gomod":
		gomodcmd.Run(rest)
	case monitorvis.WakeVerb:
		monitorvis.RunWake(rest)
	default:
		// Two readings this binary cannot tell apart. Typed by hand, it is a
		// name the caller fixes and retries. Relayed from an `endless` verb, it
		// means the installed endless-go is older than the Python CLI that
		// shelled to it — a skewed pair only the user can reinstall, and one
		// that will keep breaking a different verb every time.
		refusal.ReportIf(
			fmt.Sprintf("endless-go: unknown subcommand %q", sub),
			"an `endless` verb relayed this rather than you typing endless-go yourself",
			"retry with a subcommand from the printed list",
			"the installed endless-go is older than the endless CLI calling it, and only the user can reinstall a matching pair",
		).Command("endless-go").Detail(usageText()).Exit(2)
	}
}

// initialize validates and freezes the settings registry, then the job
// registry. Settings first: the doctor's check registry (E-2285) will resolve
// references to settings, so they must be frozen before anything that refers
// to them.
func initialize() (err error) {
	err = settings.Initialize()
	if err != nil {
		goto end
	}
	err = jobs.Initialize()
end:
	return err
}

// cfgstoreLogFile keeps go-cfgstore's own warnings out of hook.log, so a hook
// transcript is the hook's and nothing else's.
const cfgstoreLogFile = "cfgstore.log"

// resolveFaultProject is the faults package's ProjectResolver (E-1960): it turns
// a producer's explicit project id — or 0, meaning "you decide" — into the
// (id, name) pair recorded against a fault.
//
// It lives here rather than in internal/faults because that package imports
// nothing from the rest of Endless, and rather than in internal/monitor because
// the policy is the process's, not the store's: which project a fault belongs to
// when nobody said is "the one this process is working in", and only main knows
// that this process is a CLI invoked from a working directory.
//
// Read-only by construction. monitor.ProjectForCwd walks up from the cwd and
// reports nothing when no registered project encloses it; the otherwise-identical
// ProjectIDForPath auto-registers on a miss, which is right for a hook that must
// record activity somewhere and catastrophic here — recording a diagnostic would
// mint a project row for every directory anyone ever ran `endless` in.
//
// Every failure is answered with (0, ""), never with an error: attribution is a
// refinement of a fault report, and a fault that cannot say where it happened
// must still be recorded. That covers the honest cases too — a command run
// outside any registered project, or inside a sandbox whose database has no
// projects rows.
func resolveFaultProject(explicit int64) (projectID int64, name string) {
	if explicit != 0 {
		// The producer already decided WHICH project; the lookup is what proves
		// it exists. An id that resolves to no row is not attribution, it is a
		// dangling reference — errors.project_id is a foreign key, so recording
		// it would have the write rejected outright — so the fault falls back to
		// unattributed rather than to a claim nothing backs.
		_, name, err := monitor.ProjectNameByID(explicit)
		if err != nil {
			return 0, ""
		}
		return explicit, name
	}
	id, resolved, err := monitor.ProjectForCwd()
	if err != nil {
		return 0, ""
	}
	return id, resolved
}

// resolveFaultRaiser is the faults package's RaiserResolver (E-2268). The policy
// is monitor.ResolveFaultRaiser; this gathers the process facts it decides from,
// which only main can: whether this process is handling a hook, whether an agent
// harness runs it, and its environment and working directory.
//
// Here rather than in internal/faults for resolveFaultProject's reasons.
func resolveFaultRaiser(explicit faults.Raiser) faults.Raiser {
	cwd, _ := os.Getwd()
	return monitor.ResolveFaultRaiser(explicit, monitor.RaiserEnv{
		HookSession:    hookcmd.CallingSession(),
		Agent:          events.DetectedHarness() != "",
		ClaudeSession:  os.Getenv("CLAUDE_CODE_SESSION_ID"),
		EndlessSession: os.Getenv("ENDLESS_SESSION_ID"),
		Cwd:            cwd,
	})
}

func usageText() string {
	var b strings.Builder
	w := &b
	fmt.Fprintln(w, "Usage: endless-go <subcommand> [args...]")
	fmt.Fprintln(w, "Subcommands:")
	fmt.Fprintln(w, "  event          emit|validate-db|rebuild-db|migrate|upgrade|backup|reap-worktrees")
	fmt.Fprintln(w, "  correct        --target T [--key K] [--set|--insert col=v ...|--delete] --reason R  (user-only ledger correction)")
	fmt.Fprintln(w, "  hook           prompt|claude|codex")
	fmt.Fprintln(w, "  sandbox        seed|reset|claude-settings-repair")
	fmt.Fprintln(w, "  tmux           apply|status-line|active-id|show-menu")
	fmt.Fprintln(w, "  session-query  list-live|task-plan|resume-target")
	fmt.Fprintln(w, "  resume-windows --tmux-session NAME|--all-tmux-sessions [--dry-run]  (resume every restored task window)")
	fmt.Fprintln(w, "  worktree       in-use  (is this worktree still in use?)")
	fmt.Fprintln(w, "  session-status render the per-session status view (--monitor loops it)")
	fmt.Fprintln(w, "  session-monitor restart  (respawn every session-monitor pane in place)")
	fmt.Fprintln(w, "  project        resolve|ignore|activate|clear|list-ignored  (ignored directories)")
	fmt.Fprintln(w, "  project-status render the project status view (--monitor loops it)")
	fmt.Fprintln(w, "  project-window create the two-pane tmux session behind project monitor --tmux")
	fmt.Fprintln(w, "  shipped        place <kind> <project> <dir>  (a file Endless ships into projects)")
	fmt.Fprintln(w, "  spawn-window   create the tmux window that launches Claude on a task")
	fmt.Fprintln(w, "  spawn-layout   build the standard pane layout around an existing Claude pane")
	fmt.Fprintln(w, "  spawn-launch   (internal) set window options and exec claude inside the window")
	fmt.Fprintln(w, "  template       render")
	fmt.Fprintln(w, "  claim-handoff  <task-id>  (the handoff `task claim` prints to an agent)")
	fmt.Fprintln(w, "  markdown       render (markdown → colorized ANSI)")
	fmt.Fprintln(w, "  task-status    groups|get|has|sql-list|rank|label|glyph  (the task status vocabulary)")
	fmt.Fprintln(w, "  task-type      slugs|properties|get|has|with|sql-list  (what each task type declares)")
	fmt.Fprintln(w, "  delivery       slugs|properties|get|with  (what each delivery declares)")
	fmt.Fprintln(w, "  pr             rows|status|task|view|create  (pull requests across projects)")
	fmt.Fprintln(w, "  task-content   names  (the task content-kind vocabulary)")
	fmt.Fprintln(w, "  session-state  groups|get|has|sql-list|rank|label|glyph  (the session state vocabulary)")
	fmt.Fprintln(w, "  session-prime  mark the calling Claude session primed (the end of a read-in)")
	fmt.Fprintln(w, "  verify         [--keep|--report-dir] <task-id>  (run a task's Tier-0 verification suite)")
	fmt.Fprintln(w, "  jobs           list|run|retry  (the fire-once background job runner)")
	fmt.Fprintln(w, "  errors         list|show|clear|accept|decline|escalate|codes  (machine-local fault record)")
	fmt.Fprintln(w, "  settings       list [--json] [--project DIR]|migrate [FILE...]  (the registered config keys)")
	fmt.Fprintln(w, "  monitor-wake   (internal, run by tmux hooks) signal live monitors whose visibility changed")
	fmt.Fprintln(w, "  gomod          next-version|floors|release-check  (Go module release checks, for any repo)")
	return b.String()
}
