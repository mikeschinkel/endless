package verifycmd

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/mikeschinkel/endless/internal/config"
	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/verify"
	"github.com/mikeschinkel/go-dt"
)

// One `endless task verify` runs a suite on every target it declares, in
// parallel, and the task's status follows the whole run (E-2756). A target is
// a named place a suite runs: "local" is this machine, and every other name is
// a remote host the user maps to an SSH destination in verify.targets. The
// committed suite names targets; only the user's own machine config names
// hosts, because a host is one person's machine.

// runOpts is one invocation of the runner.
type runOpts struct {
	id          string
	keep        bool
	bypass      []string
	verdictFile string
}

// suite is a task's suite as loaded: a manifest (eff), or, failing that, a
// legacy verify.sh (script).
type suite struct {
	eff     *verify.Manifest
	script  dt.Filepath
	targets []string
}

// missingForms names what the suite lacks to run in sh. A
// verify.sh is an sh script, so it is a form for sh alone.
func (s suite) missingForms(sh verify.Shell) (missing []string) {
	if s.eff == nil {
		if sh != verify.ShellSh {
			missing = []string{verify.ScriptFile}
		}
		return missing
	}
	missing = s.eff.MissingForms(sh)
	return missing
}

// targetPlan is where this run goes: the targets it runs, in the suite's
// order, and the ones --bypass skipped.
type targetPlan struct {
	declared []string
	active   []string
	bypassed []string
	dests    map[string]string
}

// partial reports whether the run skips a declared target, which keeps it from
// moving the task's status.
func (p targetPlan) partial() bool {
	return len(p.bypassed) > 0
}

// localOnly reports whether the suite runs where every suite ran before
// targets existed: here, and nowhere else. Such a run prints and names its
// report exactly as it always has.
func (p targetPlan) localOnly() bool {
	return len(p.declared) == 1 && p.declared[0] == verify.TargetLocal
}

// planTargets applies --bypass to the suite's targets and resolves each remote
// one to its SSH destination. A bypass naming no declared target is refused as
// the typo it almost certainly is, and so is a remote target with no
// destination this machine knows, unless the bypass names it.
func planTargets(declared, bypass []string, mapping map[string]string) (p targetPlan, err error) {
	var unknown, unmapped []string

	p.declared = declared
	p.dests = map[string]string{}
	for _, b := range bypass {
		if !slices.Contains(declared, b) {
			unknown = append(unknown, b)
		}
	}
	if len(unknown) > 0 {
		err = NewErr(ErrUnknownBypass, "bypass", strings.Join(unknown, ","),
			"declared", strings.Join(declared, ","))
		goto end
	}
	for _, t := range declared {
		if slices.Contains(bypass, t) {
			p.bypassed = append(p.bypassed, t)
			continue
		}
		p.active = append(p.active, t)
		if t == verify.TargetLocal {
			continue
		}
		dest := strings.TrimSpace(mapping[t])
		if dest == "" {
			unmapped = append(unmapped, t)
			continue
		}
		p.dests[t] = dest
	}
	if len(unmapped) > 0 {
		err = NewErr(ErrUnmappedTarget, "targets", strings.Join(unmapped, ","),
			"setting", string(TargetsSetting))
		goto end
	}
	if len(p.active) == 0 {
		err = NewErr(ErrNothingToRun, "declared", strings.Join(declared, ","))
		goto end
	}
end:
	return p, err
}

// targetMapping reads verify.targets from the machine config.
func targetMapping() (mapping map[string]string, err error) {
	var cfg *config.EndlessConfig

	cfg, err = config.Load("")
	if err != nil {
		err = NewErr(ErrReadingTargets, err)
		goto end
	}
	mapping = cfg.Verify.Targets
end:
	return mapping, err
}

// probeAll probes every remote target at once.
func probeAll(dests map[string]string) (hosts map[string]*remoteHost, err error) {
	var mu sync.Mutex
	var wg sync.WaitGroup
	var errs []error

	hosts = map[string]*remoteHost{}
	for t, d := range dests {
		wg.Add(1)
		go func() {
			defer wg.Done()
			h, perr := probeHost(t, d)
			mu.Lock()
			defer mu.Unlock()
			if perr != nil {
				errs = append(errs, perr)
				return
			}
			hosts[t] = h
		}()
	}
	wg.Wait()
	if len(errs) > 0 {
		err = CombineErrs(errs)
		hosts = nil
	}
	return hosts, err
}

// preflight refuses, before any target starts, a suite some target cannot run
// as written: a part with no form for that target's shell (E-2756, Q7-d), or,
// on a remote target, a check that needs an Endless-only feature — `as =
// "agent"` or `tmux = true`, which exist for Endless's own suites (E-2764).
func preflight(s suite, p targetPlan, hosts map[string]*remoteHost) (err error) {
	var problems []string

	for _, t := range p.active {
		sh := verify.ShellSh
		if h, ok := hosts[t]; ok {
			sh = h.shell
		}
		for _, m := range s.missingForms(sh) {
			problems = append(problems, fmt.Sprintf("%s (%s): %s", t, sh, m))
		}
	}
	if len(problems) > 0 {
		err = NewErr(ErrMissingForms, "missing", strings.Join(problems, "; "))
		goto end
	}
	if s.eff == nil {
		goto end
	}
	for t := range hosts {
		for i, c := range s.eff.Checks {
			if c.As == verify.AsAgent || c.Tmux {
				problems = append(problems, fmt.Sprintf("%s: check %d", t, i+1))
			}
		}
	}
	if len(problems) > 0 {
		err = NewErr(ErrRemoteUnsupported, "checks", strings.Join(problems, "; "))
	}
end:
	return err
}

// targetOutcome is one target's run.
type targetOutcome struct {
	target string
	dest   string
	code   int
	report dt.Filepath
	err    error
	out    *bytes.Buffer
}

// status is the verdict file's word for the outcome.
func (o targetOutcome) status() (s string) {
	switch {
	case o.err != nil:
		s = "error"
	case o.code == 0:
		s = "passed"
	default:
		s = "failed"
	}
	return s
}

// runTargets runs every active target concurrently and prints each target's
// output as one block, headed with its name, as it finishes: live output from
// several machines interleaved cannot be read. A run with one target writes
// straight to the terminal, as every run did before targets existed.
func runTargets(o runOpts, s suite, root dt.DirPath, p targetPlan, hosts map[string]*remoteHost, sha string) (stamp string, outcomes []targetOutcome) {
	var done chan targetOutcome
	var single bool

	stamp = time.Now().UTC().Format(ReportTimeLayout)
	single = len(p.active) == 1
	done = make(chan targetOutcome, len(p.active))
	for _, t := range p.active {
		go func() {
			out := targetOutcome{target: t, dest: p.dests[t]}
			var w io.Writer = os.Stdout
			// A verify.sh's own stderr is its own stream, not Endless's: it
			// reaches the reader unchanged (see execScript).
			var errw io.Writer = refusal.Passthrough()
			if !single {
				out.out = &bytes.Buffer{}
				w, errw = out.out, out.out
			}
			stem := stamp
			if !p.localOnly() {
				stem += "-" + t
			}
			title := verify.NormalizeTaskID(o.id)
			if !p.localOnly() {
				title += " on " + targetLabel(t, out.dest)
			}
			if t == verify.TargetLocal {
				out.code, out.report, out.err = runLocalTarget(o, s, root, stem, title, w, errw)
			} else {
				out.code, out.report, out.err = runRemoteTarget(o, s, root, hosts[t], sha, stamp, stem, title, w)
			}
			done <- out
		}()
	}
	for range p.active {
		out := <-done
		if out.out != nil {
			fmt.Printf("── %s ──\n", targetLabel(out.target, out.dest))
			_, _ = os.Stdout.Write(out.out.Bytes())
			if out.err != nil {
				fmt.Println(classify(out.err).Render())
			}
			fmt.Println()
		}
		outcomes = append(outcomes, out)
	}
	// Report in the suite's order, whatever order they finished in.
	slices.SortFunc(outcomes, func(a, b targetOutcome) int {
		return slices.Index(p.active, a.target) - slices.Index(p.active, b.target)
	})
	return stamp, outcomes
}

// targetLabel names a target for a person: its name, and for a remote target
// the destination it ran on.
func targetLabel(target, dest string) (label string) {
	label = target
	if dest != "" {
		label += " (" + dest + ")"
	}
	return label
}

// printRunSummary closes a run of more than one target, or of a bypassed one,
// with one line per target and the combined verdict.
func printRunSummary(id string, p targetPlan, outcomes []targetOutcome) (passed bool) {
	passed = true
	fmt.Printf("verify %s — %d target(s)\n", verify.NormalizeTaskID(id), len(p.declared))
	for _, o := range outcomes {
		mark := "✓"
		if o.status() != "passed" {
			mark = "✗"
			passed = false
		}
		fmt.Printf("  %s %s %s\n", mark, targetLabel(o.target, o.dest), o.status())
	}
	for _, b := range p.bypassed {
		fmt.Printf("  – %s bypassed\n", b)
	}
	verdict := "PASSED"
	if !passed {
		verdict = "FAILED"
	}
	if p.partial() {
		verdict += " (partial: bypassed targets never move the task's status)"
	}
	fmt.Println(verdict)
	return passed
}

// verdict is what the runner tells `endless task verify` about a run, so the
// status it moves follows the run and not just the exit code: a refusal is not
// a test failure, and a bypassed run moves nothing.
type verdict struct {
	Run      string          `json:"run"`
	Declared []string        `json:"declared"`
	Bypassed []string        `json:"bypassed"`
	Targets  []verdictTarget `json:"targets"`
}

// verdictTarget is one executed target in a verdict.
type verdictTarget struct {
	Name   string `json:"name"`
	Dest   string `json:"destination,omitempty"`
	Status string `json:"status"`
	Report string `json:"report,omitempty"`
}

// writeVerdict writes the verdict file named by --verdict-file.
func writeVerdict(file, stamp string, p targetPlan, outcomes []targetOutcome) (err error) {
	var v verdict
	var data []byte

	v.Run = stamp
	v.Declared = p.declared
	v.Bypassed = p.bypassed
	if v.Bypassed == nil {
		v.Bypassed = []string{}
	}
	for _, o := range outcomes {
		v.Targets = append(v.Targets, verdictTarget{
			Name: o.target, Dest: o.dest, Status: o.status(), Report: string(o.report),
		})
	}
	data, err = json.MarshalIndent(v, "", "  ")
	if err != nil {
		err = NewErr(ErrWritingVerdict, err)
		goto end
	}
	err = os.WriteFile(file, data, 0o644)
	if err != nil {
		err = NewErr(ErrWritingVerdict, err, "file", file)
	}
end:
	return err
}

// headCommit is the commit a remote target tests. `endless task verify` has
// already refused a dirty tree, so HEAD is exactly the code the report names.
func headCommit(root dt.DirPath) (sha string, err error) {
	var out []byte

	out, err = exec.Command("git", "-C", string(root), "rev-parse", "HEAD").Output()
	if err != nil {
		err = NewErr(ErrResolvingCommit, err, "root", root)
		goto end
	}
	sha = strings.TrimSpace(string(out))
end:
	return sha, err
}

// projectSlug names the project in a remote run's directory: its configured
// name, else its checkout's directory name.
func projectSlug(root dt.DirPath) (slug string) {
	cfg, err := config.LoadProject(root)
	if err == nil && cfg.Name != "" {
		slug = cfg.Name
		return slug
	}
	slug = filepath.Base(string(root))
	return slug
}

// runRemoteTarget runs the suite on one remote host: it unpacks the tested
// commit into a fresh run directory there, runs setup, the checks and
// teardown through the host's shell, and normalizes, merges and records the
// results here. The run directory is removed afterwards unless --keep.
func runRemoteTarget(o runOpts, s suite, root dt.DirPath, h *remoteHost, sha, stamp, stem, title string, w io.Writer) (code int, report dt.Filepath, err error) {
	var x *sshExecutor
	var results []checkResult
	var merged *verify.Report
	var setup, teardownSteps []string

	x = &sshExecutor{
		host:   h,
		runDir: path.Join(remoteBase, projectSlug(root), strings.ToLower(verify.NormalizeTaskID(o.id))+"-"+stamp),
	}
	x.env = remoteEnv(h, x, o.id, s)

	err = x.prepare(root, sha)
	if err != nil {
		goto end
	}
	defer func() {
		if o.keep {
			fmt.Fprintf(w, "kept remote run dir on %s: %s\n", h.target, x.rel())
			return
		}
		if cerr := x.cleanup(); cerr != nil {
			fmt.Fprintf(w, "could not remove the run dir on %s (%s); the verdict is unaffected: %v\n",
				h.target, x.rel(), cerr)
		}
	}()

	if s.eff != nil {
		setup = s.eff.Setup.For(h.shell)
		teardownSteps = s.eff.Teardown.For(h.shell)
	}
	defer func() {
		for i, step := range teardownSteps {
			_, stderr, exit, terr := x.Exec(step, "")
			if terr != nil || exit != 0 {
				fmt.Fprintf(w, "teardown step %d on %s failed (exit %d); the verdict is unaffected: %s%v\n",
					i, h.target, exit, tail(stderr), terr)
			}
		}
	}()
	for i, step := range setup {
		_, stderr, exit, serr := x.Exec(step, "")
		if serr != nil {
			err = NewErr(ErrSetupStep, serr, "index", i, "step", step, "target", h.target)
			goto end
		}
		if exit != 0 {
			err = NewErr(ErrSetupStep, "index", i, "step", step, "exit", exit,
				"stderr", tail(stderr), "target", h.target)
			goto end
		}
	}

	if s.eff == nil {
		results, code, err = runRemoteScript(x, o.id)
	} else {
		results, err = runChecks(s.eff.Checks, func(int, verify.Check) (verify.Executor, error) {
			return x, nil
		})
	}
	if err != nil {
		goto end
	}

	merged = mergeResults(results)
	report, err = writeCTRF(o.id, stem, merged)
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

// remoteEnv is the environment a remote target's commands run under: the
// suite's [env] table, expanded against the HOST's environment — a value
// naming $HOME means the host's home, not this machine's — plus the variables
// that tell a suite about its run.
func remoteEnv(h *remoteHost, x *sshExecutor, id string, s suite) (env []string) {
	var keys []string
	var table map[string]string

	env = []string{
		EnvTaskID + "=" + verify.NormalizeTaskID(id),
		EnvSuiteDir + "=" + h.join(h.home(), x.rel("tree", verify.SuitesDir, strings.ToLower(verify.NormalizeTaskID(id)))),
	}
	if s.eff != nil {
		table = s.eff.Env
	}
	keys = make([]string, 0, len(table))
	for k := range table {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	for _, k := range keys {
		env = append(env, k+"="+os.Expand(table[k], h.lookupEnv))
	}
	return env
}

// runRemoteScript runs a legacy verify.sh on a posix host (preflight refuses
// one anywhere else), with its TAP stream written into the run's reports
// directory and copied back.
func runRemoteScript(x *sshExecutor, id string) (results []checkResult, code int, err error) {
	var stderr, raw []byte
	var rpt *verify.Report
	var script string

	script = path.Join(verify.SuitesDir, strings.ToLower(verify.NormalizeTaskID(id)), verify.ScriptFile)
	x.env = append(x.env, EnvTAPPath+"="+x.ReportFile(tapFile))
	_, stderr, code, err = x.Exec("sh "+x.Shell().Quote(script), "")
	if err != nil {
		err = NewErr(ErrScriptStart, err, "script", script, "stderr", tail(stderr))
		goto end
	}
	raw, err = x.ReadReport(tapFile)
	switch {
	case err != nil || len(bytes.TrimSpace(raw)) == 0:
		err = nil
		rpt = verify.ExitCodeReport(verify.ScriptFile, code)
	default:
		rpt, err = verify.Normalize(verify.FormatTAP, raw)
		if err != nil {
			goto end
		}
		verify.AppendExitFailure(rpt, verify.ScriptFile, code)
	}
	results = []checkResult{{index: 0, label: verify.ScriptFile, report: rpt}}
end:
	return results, code, err
}
