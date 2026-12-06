// Package verifycmd implements the `endless-go verify` subcommand: the Tier-0
// verification runner (E-1603). It reads a task's discovered verify.toml
// (E-1602/E-1611/E-1618), runs the suite under generic, app-agnostic isolation
// — a fresh per-run temp directory plus a temp HOME and temp XDG_CONFIG_HOME so
// the suite cannot read or pollute the developer's real home/config — invokes
// each [[check]] instrumented to emit its native result stream, normalizes and
// merges the streams to one CTRF report (E-1604), prints a pass/fail summary,
// and exits 0 on all-pass / non-zero otherwise.
//
// The runner is deliberately app-agnostic: it knows nothing about any specific
// application's state (no task DB, no SQLite). Replacing HOME and
// XDG_CONFIG_HOME is generic isolation — it makes the developer's real config
// unreachable (ED-1583) — and it does NOT hand an Endless-as-SUT suite a fresh
// database: a suite runs in its task's worktree, whose sandbox is addressed by
// `--db sandbox`, not by either variable. Starting that sandbox fresh is a
// separate job (E-1608), not a side effect of this isolation.
//
// Every run starts from a fresh sandbox (E-1608): before any setup step or
// check, the runner resets the worktree's canonical sandbox through the same
// `sandbox reset` a user runs. Freshness is designed in here rather than
// inherited from HOME/XDG isolation.
//
// Tier-0 boundary: a suite that declares needs (substrate escalation, Stage 3+)
// or seed (E-1606) fails loudly rather than run something weaker than asked.
package verifycmd

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"

	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/verify"
	"github.com/mikeschinkel/go-dt"
)

// checkResult pairs a check's position and label with its normalized report so
// the summary can render one line per check before the merged totals. echoed
// means the check's own output already reached the terminal (a script suite
// runs uncaptured), so the summary does not repeat its failures.
type checkResult struct {
	index  int
	label  string
	report *verify.Report
	echoed bool
}

// checkLabel is what the summary calls a check: its name, else its runner, else
// "sh" for an unnamed shell check (whose command is too long for the line).
func checkLabel(chk verify.Check) (label string) {
	switch {
	case chk.Name != "":
		label = chk.Name
	case chk.Sh != "":
		label = "sh"
	default:
		label = chk.Runner
	}
	return label
}

// Run is the `endless-go verify` entry point. It takes a single positional task
// id (the suite directory name, e.g. E-1234) and an optional --keep flag. The
// task id is required: resolving "the cwd's task" is the Python CLI's job (it
// owns session/worktree context) and it passes the id through explicitly.
func Run(args []string) {
	var keep, printDir *bool
	var bypass, verdictFile *string
	var rest []string
	var dir dt.DirPath
	var code int
	var err error

	fs := refusal.NewFlags("verify")
	keep = fs.Bool("keep", false,
		"Keep the per-run temp dir (isolated HOME/XDG + intermediates) for debugging")
	printDir = fs.Bool("report-dir", false,
		"Print the directory this task's run reports are written to, and run nothing")
	bypass = fs.String("bypass", "",
		"Comma-separated targets to skip; a run that skips any never moves the task's status")
	verdictFile = fs.String("verdict-file", "",
		"Write the run's per-target verdict as JSON to this file")
	if err = fs.Parse(args); err != nil {
		// flag.ExitOnError used to print and exit from inside the flag package,
		// which is why there was nothing to classify at this line before. Both
		// of its exits are reproduced here, with flag's own text in both cases
		// so a person reads exactly what they read before: 0 for -h, which is a
		// notice and not a refusal, and 2 for a flag that has to be retyped.
		if errors.Is(err, flag.ErrHelp) {
			refusal.Info(fs.Output()).Print()
			os.Exit(0)
		}
		refusal.NoReport(err.Error(), "Correct the flag and retry").
			Command("verify").Text(fs.Output()).Exit(2)
	}
	rest = fs.Args()
	if len(rest) != 1 {
		// run_verify always passes exactly one id, so a wrong count is somebody
		// invoking the binary by hand.
		refusal.NoReport(
			"Usage: endless-go verify [--keep] [--bypass t1,t2] [--verdict-file F] <task-id> | --report-dir <task-id>",
			"Pass exactly one task id and retry",
		).Command("verify").Exit(2)
	}

	if *printDir {
		// `endless task verify` asks rather than re-deriving the cache dir, so
		// where reports live has one definition: reportDir (E-2243).
		dir, err = reportDir(rest[0])
		if err != nil {
			classify(err).Exit(1)
		}
		fmt.Println(string(dir))
		os.Exit(0)
	}

	code, err = run(runOpts{
		id: rest[0], keep: *keep, bypass: splitList(*bypass), verdictFile: *verdictFile,
	})
	if err != nil {
		classify(err).Exit(1)
	}
	os.Exit(code)
}

// classify names the class of every error `run` can return, at the one place
// they all pass through.
//
// Doing it here rather than at each construction is what the shape of this
// package allows: the errors are doterr sentinels whose rendering — the
// sentinel chain plus the key=value tail — is what a person reads, and the
// sentinel is also what says which failure happened. So the switch resolves the
// inventory's CONDITIONAL relay row in code instead of handing the agent a
// question, for everything except the four that genuinely turn on WHO wrote the
// thing that failed. Nothing this process can see answers that, so those stay
// ReportIf and the agent, which holds the conversation, decides.
//
// The default is a fault, and deliberately: errors from internal/verify carry
// no class yet, and "nobody decided" has to read as Endless failing rather than
// as a quiet invitation to retry. When that package is converted its rows will
// arrive already classified and belong above this line, not below it.
func classify(err error) *refusal.Error {
	var foreign *ForeignLandedSuite

	// The message a person has always read, prefix and all.
	msg := fmt.Sprintf("endless-go verify: %v", err)

	switch {
	case errors.As(err, &foreign):
		// The refusal says what to run instead, so there is nothing to
		// escalate — and it is multi-line, so the verdict carries a compression
		// of it while Text keeps the paragraphs a person reads.
		return refusal.NoReport(
			fmt.Sprintf("endless-go verify: refusing to run %s's verification suite — it has landed, and it is not yours",
				foreign.Requested),
			"Verify your own task instead, or run from your task's worktree",
		).Command("verify").Text(msg)

	case errors.Is(err, ErrNoSuiteForTask):
		return refusal.NoReport(msg,
			"Re-check the task id, or author verify.toml in the directory named above").
			Command("verify")

	case errors.Is(err, ErrTierNotSupported):
		return refusal.ReportIf(msg,
			"the user wrote the needs this manifest declares",
			"restate the manifest without needs and retry",
			"running the suite weaker than it asked for is theirs to allow",
		).Command("verify")

	case errors.Is(err, ErrSeedNotSupported):
		return refusal.ReportIf(msg,
			"the user wrote the seed this manifest declares",
			"restate the manifest without seed and retry",
			"dropping it weakens the proof they asked for",
		).Command("verify")

	case errors.Is(err, ErrScriptStart):
		return refusal.NoReport(msg,
			"Make verify.sh executable and give it a valid shebang, then retry").
			Command("verify")

	case errors.Is(err, ErrSetupStep):
		return refusal.ReportIf(msg,
			"the step failed because a tool the user has to install is missing",
			"fix the setup step and retry",
			"installing that tool is theirs to do",
		).Command("verify")

	case errors.Is(err, ErrCheckFailedNoResults):
		return refusal.ReportIf(msg,
			"the captured stderr names a tool the user has to install",
			"fix the build error or the check command and retry",
			"installing that tool is theirs to do",
		).Command("verify")

	case errors.Is(err, ErrProjectRootNotFound):
		return refusal.ReportIf(msg,
			"this project was never initialized for Endless",
			"cd into the project checkout and retry",
			"initializing a project is theirs to choose",
		).Command("verify")

	case errors.Is(err, ErrResolvingRoot):
		return refusal.Report(msg,
			"what to do about a working directory that can no longer be resolved").
			Command("verify")

	case errors.Is(err, ErrMakingRunDir):
		return refusal.Report(msg,
			"whether to free space or point TMPDIR at a writable directory").
			Command("verify")

	case errors.Is(err, ErrIsolatingEnv):
		return refusal.Report(msg,
			"what to do about a temp directory Endless just created and cannot write into").
			Command("verify")

	case errors.Is(err, ErrFixtureTmux):
		return refusal.ReportIf(msg,
			"tmux is not installed on this machine",
			"fix the check's tmux use and retry",
			"installing tmux is theirs to do",
		).Command("verify")

	case errors.Is(err, ErrSnapshottingSuite):
		return refusal.Report(msg,
			"what to do about a suite Endless could not copy into a temp directory it just created").
			Command("verify")

	case errors.Is(err, ErrWritingCTRF):
		return refusal.Report(msg,
			"whether to fix the cache directory — the suite ran, but its verdict could not be written").
			Command("verify")

	case errors.Is(err, ErrUnmappedTarget):
		return refusal.NoReport(msg,
			`Map each target to its SSH destination under "verify": {"targets": {...}} in ~/.config/endless/config.json, or pass --bypass <target> to run without it`).
			Command("verify")

	case errors.Is(err, ErrUnknownBypass), errors.Is(err, ErrNothingToRun):
		return refusal.NoReport(msg,
			"Name only targets the suite declares in --bypass, and leave at least one to run").
			Command("verify")

	case errors.Is(err, ErrMissingForms):
		return refusal.NoReport(msg,
			"Give each listed part a form for that shell — a `powershell` key beside `sh`, or setup/teardown keyed by shell — or --bypass the target").
			Command("verify")

	case errors.Is(err, ErrRemoteUnsupported):
		return refusal.NoReport(msg,
			"Run checks that use `as` or `tmux` on local only: a remote target cannot provide them").
			Command("verify")

	case errors.Is(err, ErrScriptTooLong):
		return refusal.NoReport(msg,
			"Shorten the check's command or the suite's [env] values for this target").
			Command("verify")

	case errors.Is(err, ErrRemoteUnreachable):
		return refusal.Report(msg,
			"whether the host is up and reachable as that destination — ssh to it once by hand to accept its host key and confirm the key-based login works").
			Command("verify")

	case errors.Is(err, ErrRemoteNoShell), errors.Is(err, ErrRemoteNoTar):
		return refusal.Report(msg,
			"installing what the host is missing: a remote target needs PowerShell or a POSIX sh, and tar").
			Command("verify")

	case errors.Is(err, ErrRemotePrepare), errors.Is(err, ErrRemoteFetch):
		return refusal.Report(msg,
			"what is wrong on the remote host — its disk, its tar, or the user's permissions there").
			Command("verify")

	case errors.Is(err, ErrReadingTargets):
		return refusal.Report(msg,
			"how to fix ~/.config/endless/config.json so verify can read verify.targets").
			Command("verify")

	case errors.Is(err, verify.ErrNoResultStream):
		// The script path's stat/read of the TAP file in the run dir. The
		// driver path shares this sentinel with a condition of its own
		// (internal/verify's row); it is left as that package's to resolve.
		return refusal.Report(msg,
			"what to do about a result stream the run directory would not yield").
			Command("verify")
	}
	return refusal.Faultf("%s", msg).Cause(err).Command("verify")
}

// splitList splits a comma-separated flag value, dropping empty items.
func splitList(v string) (items []string) {
	for item := range strings.SplitSeq(v, ",") {
		item = strings.TrimSpace(item)
		if item != "" {
			items = append(items, item)
		}
	}
	return items
}

// run orchestrates one verification across every target the suite declares
// (E-2756). It returns an exit code (0 only when every executed target passed)
// and a non-nil error for anything that stops the run before a verdict: bad
// discovery, a refused target plan, an unreachable host, a suite with no form
// for a target's shell. With one target, that target's own infrastructure
// failure is that error too, exactly as before targets existed; with several,
// each target's failure is printed in its own block and the run fails.
func run(o runOpts) (code int, err error) {
	var root dt.DirPath
	var s suite
	var mapping map[string]string
	var p targetPlan
	var hosts map[string]*remoteHost
	var sha string
	var outcomes []targetOutcome
	var stamp string

	root, err = findProjectRoot()
	if err != nil {
		goto end
	}

	// The own-task-only refusal comes FIRST — before discovery, before the temp
	// dir, before anything runs. Nothing below this line may execute on behalf
	// of a task that is not the caller's.
	err = guardOwnTaskOnly(o.id, root)
	if err != nil {
		goto end
	}

	s, err = loadSuite(root, o.id)
	if err != nil {
		goto end
	}

	if len(s.targets) > 1 || s.targets[0] != verify.TargetLocal || len(o.bypass) > 0 {
		mapping, err = targetMapping()
		if err != nil {
			goto end
		}
	}
	p, err = planTargets(s.targets, o.bypass, mapping)
	if err != nil {
		goto end
	}
	hosts, err = probeAll(p.dests)
	if err != nil {
		goto end
	}
	err = preflight(s, p, hosts)
	if err != nil {
		goto end
	}
	if len(hosts) > 0 {
		sha, err = headCommit(root)
		if err != nil {
			goto end
		}
	}

	stamp, outcomes = runTargets(o, s, root, p, hosts, sha)
	if o.verdictFile != "" {
		if verr := writeVerdict(o.verdictFile, stamp, p, outcomes); verr != nil {
			err = verr
			goto end
		}
	}

	if len(p.active) == 1 && !p.partial() {
		// One target, as every run was before targets existed: its own
		// failure is the run's.
		code, err = outcomes[0].code, outcomes[0].err
		goto end
	}
	if !printRunSummary(o.id, p, outcomes) {
		code = 1
	}
end:
	return code, err
}

// loadSuite reads the task's suite — its manifest, else its verify.sh — and
// where it runs. A manifest is the documented form and wins when a task has
// both, so the script is a FALLBACK rather than a second search path: same
// directory, other filename. A script suite takes its targets from the
// project's verify.toml, having none of its own.
func loadSuite(root dt.DirPath, id string) (s suite, err error) {
	var scripts map[string]dt.Filepath
	var ok bool
	var pc *verify.ProjectConfig

	// Only this task's suite is read: another task's, landed and since rotted,
	// must not refuse this run.
	s.eff, ok, err = verify.LoadSuite(root, id)
	if err != nil {
		goto end
	}
	if ok {
		// Tier-0 boundary. needs selects a heavier substrate (containers/PTY,
		// Stage 3+); seed is E-1606. Running unisolated or unseeded would
		// silently do less than the manifest asked, so refuse loudly instead.
		if len(s.eff.Needs) > 0 {
			err = NewErr(ErrTierNotSupported, "task", id, "needs", strings.Join(s.eff.Needs, ", "))
			goto end
		}
		if len(s.eff.Seed) > 0 {
			err = NewErr(ErrSeedNotSupported, "task", id, "seed", strings.Join(s.eff.Seed, ", "))
			goto end
		}
		s.targets = s.eff.EffectiveTargets()
		goto end
	}

	scripts, err = verify.DiscoverScripts(root)
	if err != nil {
		goto end
	}
	s.script, ok = scripts[verify.NormalizeTaskID(id)]
	if !ok {
		err = NewErr(ErrNoSuiteForTask,
			"task", id, "dir", suiteDir(root, id),
			"looked_for", verify.ManifestFile+", "+verify.ScriptFile,
			"suites_found", suiteCount(root, scripts), "root", root)
		goto end
	}
	pc, err = verify.LoadProjectConfig(root)
	if err != nil {
		goto end
	}
	s.targets = []string{verify.TargetLocal}
	if pc != nil && len(pc.Targets) > 0 {
		s.targets = slices.Clone(pc.Targets)
	}
end:
	return s, err
}

// runLocalTarget runs the suite on this machine.
func runLocalTarget(o runOpts, s suite, root dt.DirPath, stem, title string, w, errw io.Writer) (code int, report dt.Filepath, err error) {
	if s.eff == nil {
		code, report, err = runScriptSuite(o.id, s.script, root, o.keep, stem, title, w, errw)
		return code, report, err
	}
	code, report, err = runLocalManifest(o.id, s.eff, root, o.keep, stem, title, w)
	return code, report, err
}

// runLocalManifest runs a manifest suite here, under the Tier-0 isolation:
// a fresh run dir, a temp HOME/XDG, a fresh sandbox, a private tmux server.
// Only the local target does any of that, or the built-in go.mod rows; they
// exist for this machine and for Endless's own suites.
func runLocalManifest(id string, eff *verify.Manifest, root dt.DirPath, keep bool, stem, title string, w io.Writer) (code int, report dt.Filepath, err error) {
	var runDir, tmuxDir, reportsDir dt.DirPath
	var env []string
	var results, builtin []checkResult
	var merged *verify.Report

	runDir, err = makeRunDir()
	if err != nil {
		goto end
	}
	tmuxDir, err = makeTmuxDir()
	if err != nil {
		_ = runDir.RemoveAll()
		goto end
	}
	// Teardown is registered BEFORE setup runs so a failing setup step still
	// triggers teardown + cleanup (E-1618's shell-trap parity). env is captured
	// by reference; if isolation below fails it stays nil and teardown skips its
	// steps (they must run under the isolated env or not at all).
	defer teardown(root, &env, eff.Teardown.For(verify.ShellSh), runDir, tmuxDir, keep)

	env, err = prepareEnv(id, root, runDir, tmuxDir)
	if err != nil {
		goto end
	}
	// The suite's own env table goes on last, so setup, every check, teardown
	// (through the pointer above) and the built-in rows all see it.
	env = applySuiteEnv(env, eff.Env)

	// Preconditions, in order: provision (Tier-0 no-op) -> setup -> seed
	// (guarded out above). A failing setup step aborts loudly.
	err = runSetup(eff.Setup.For(verify.ShellSh), root, env)
	if err != nil {
		goto end
	}

	// The built-in rows: a Go worktree's go.mod tidiness without go.work
	// (E-2569). They run after setup, so a suite can prepare what they read —
	// a file GOPROXY serving versions that exist only once the task lands
	// (E-2586) — but they still come first in the summary and the CTRF.
	builtin, err = runGoModChecks(root, env)
	if err != nil {
		goto end
	}

	reportsDir = runDir.Join("reports")
	err = reportsDir.MkdirAll(0o755)
	if err != nil {
		err = NewErr(ErrMakingRunDir, err, "dir", reportsDir)
		goto end
	}
	results, err = runChecks(eff.Checks, localExecutorFor(root, env, reportsDir, tmuxDir))
	if err != nil {
		goto end
	}
	results = append(builtin, results...)

	merged = mergeResults(results)
	report, err = writeCTRF(id, stem, merged)
	if err != nil {
		goto end
	}

	printSummary(w, title, results, merged, report)
	if merged.Results.Summary.Failed > 0 || merged.Results.Summary.Tests == 0 {
		code = 1
	}

end:
	return code, report, err
}

// prepareEnv builds the environment a suite runs under, in the order each step
// needs: a person's environment from the caller's (E-2278), the sandbox reset
// under it while the real HOME is still in place, then isolation, the suite's
// own variables, and the agent environment file `as_agent` reads.
func prepareEnv(id string, root, runDir, tmuxDir dt.DirPath) (env []string, err error) {
	var person []string
	var agentFile dt.Filepath

	person = personEnv(os.Environ(), tmuxDir)
	err = resetSandbox(root, person)
	if err != nil {
		goto end
	}
	env, err = isolatedEnv(runDir, person)
	if err != nil {
		goto end
	}
	err = writeEndlessTmuxConfig(env, tmuxDir)
	if err != nil {
		goto end
	}
	env, err = suiteEnv(env, id, root)
	if err != nil {
		goto end
	}
	agentFile, err = writeAgentEnv(runDir)
	if err != nil {
		goto end
	}
	env = append(env, EnvAgentEnvFile+"="+string(agentFile))
end:
	if err != nil {
		env = nil
	}
	return env, err
}

// suiteCount reports how many DISTINCT tasks have a suite, in either form.
//
// It is a count and not a listing on purpose. The error used to enumerate every
// discovered id, which was useful while two tasks had manifests and became a
// two-hundred-id wall the moment every task's script moved into this tree — and
// a wall of ids is not a listing, it is the reader's answer buried in noise.
// What actually helps is already in the error: the directory the suite would
// live in and both filenames it was looked for under. The count only says
// whether discovery found anything at all, which distinguishes "you typed the
// wrong id" from "this project has no suites".
func suiteCount(root dt.DirPath, scripts map[string]dt.Filepath) (n int) {
	var seen map[string]bool

	// A manifest is counted by its file alone, never parsed: a malformed one
	// still says the project has suites.
	seen, _ = verify.ManifestIDs(root)
	if seen == nil {
		seen = make(map[string]bool, len(scripts))
	}
	for id := range scripts {
		seen[id] = true
	}
	n = len(seen)
	return n
}

// suiteDir renders the directory a task's suite would live in, for the
// not-found error. Naming the directory alongside both filenames turns "no
// suite" into an instruction: this is where it goes, and this is what it is
// called.
func suiteDir(root dt.DirPath, id string) (dir string) {
	return string(root.Join(verify.SuitesDir, strings.ToLower(id)))
}
