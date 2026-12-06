package verifycmd

import (
	"bytes"
	"errors"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"

	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/verify"
	"github.com/mikeschinkel/go-dt"
)

// findProjectRoot walks up from the current directory to the first ancestor that
// contains a .endless directory — the project (or worktree) checkout root whose
// .endless/tasks/*/verify.toml suites LoadSuite reads. It fails loudly if none is
// found before the filesystem root.
func findProjectRoot() (root dt.DirPath, err error) {
	var cwd, dir, parent dt.DirPath
	var exists bool

	cwd, err = dt.Getwd()
	if err != nil {
		err = NewErr(ErrResolvingRoot, err)
		goto end
	}
	for dir = cwd; ; dir = parent {
		exists, _ = dir.Join(".endless").Exists()
		if exists {
			root = dir
			goto end
		}
		parent = dir.Dir()
		if parent == dir {
			err = NewErr(ErrProjectRootNotFound, "cwd", cwd)
			goto end
		}
	}
end:
	return root, err
}

// makeRunDir creates a fresh per-run temp directory (the Tier-0 isolation
// substrate: it holds the temp HOME/XDG and per-check intermediates). The OS
// temp root gives each run — and so each concurrent `endless task verify` — its own
// unique directory, which is what keeps concurrent runs from colliding.
//
// The path is CANONICALIZED, and that is load-bearing rather than tidy. On
// macOS os.MkdirTemp returns /var/folders/..., and /var is a symlink to
// /private/var — so without this every suite runs under a $HOME reached through
// a symlink, which a real home directory almost never is. Code that compares a
// resolved path against filepath.Join(os.UserHomeDir(), ...) then fails, in a
// suite that has nothing to do with the change being verified.
//
// That is an artifact of the isolation MECHANISM, not a property of the system
// under test, and the runner's whole job is to substitute HOME transparently.
// It is also platform-dependent: the same suite passes on Linux, where /tmp is
// not symlinked, and fails on macOS. A runner whose verdict depends on the OS's
// mktemp implementation reports failures against the wrong task, which is the
// one thing a verification front door must never do (E-2094).
//
// Resolution failure is not fatal. A directory this process just created should
// always resolve; if it somehow does not, running under the unresolved path is
// far better than refusing to verify at all.
func makeRunDir() (dir dt.DirPath, err error) {
	var s, resolved string
	var rerr error

	s, err = os.MkdirTemp("", "endless-verify-")
	if err != nil {
		err = NewErr(ErrMakingRunDir, err)
		goto end
	}
	resolved, rerr = filepath.EvalSymlinks(s)
	if rerr == nil {
		s = resolved
	}
	dir = dt.DirPath(s)
end:
	return dir, err
}

// isolatedEnv creates the temp HOME and XDG_CONFIG_HOME under runDir and returns
// the environment the suite runs under: base — the person's environment
// personEnv built from the caller's — with HOME and XDG_CONFIG_HOME replaced so
// the suite cannot read or pollute the developer's real home/config. Generic
// isolation, and nothing here is app-specific: both variables are replaced
// because either may locate a tool's config, Endless's main database included
// (E-2186: main follows XDG_CONFIG_HOME, then HOME).
func isolatedEnv(runDir dt.DirPath, base []string) (env []string, err error) {
	var home, xdg dt.DirPath

	home = runDir.Join("home")
	xdg = runDir.Join("xdg")
	err = home.MkdirAll(0o755)
	if err != nil {
		err = NewErr(ErrIsolatingEnv, err, "dir", home)
		goto end
	}
	err = xdg.MkdirAll(0o755)
	if err != nil {
		err = NewErr(ErrIsolatingEnv, err, "dir", xdg)
		goto end
	}
	env = replaceEnv(base, string(home), string(xdg))
	env = overrideEnv(env, callerBuildCaches(base))
end:
	return env, err
}

// overrideEnv returns base with every key in kvs dropped and kvs appended, so
// an exported-but-empty entry cannot shadow or duplicate the value set here.
func overrideEnv(base, kvs []string) (env []string) {
	env = make([]string, 0, len(base)+len(kvs))
	for _, kv := range base {
		key, _, _ := strings.Cut(kv, "=")
		if !slices.ContainsFunc(kvs, func(s string) bool { return strings.HasPrefix(s, key+"=") }) {
			env = append(env, kv)
		}
	}
	return append(env, kvs...)
}

// applySuiteEnv returns env with the suite's env table set over it. Each value
// has its $VAR and ${VAR} references expanded against env as it stands before
// any of the table is applied, so $HOME is the run's isolated HOME and
// $ENDLESS_VERIFY_DIR the suite directory, one entry cannot refer to another,
// and an unset variable expands to the empty string as in a shell. Keys are
// applied in sorted order so the environment is the same on every run.
func applySuiteEnv(env []string, table map[string]string) (out []string) {
	var keys, kvs []string

	if len(table) == 0 {
		return env
	}
	keys = slices.Sorted(maps.Keys(table))
	kvs = make([]string, 0, len(keys))
	for _, k := range keys {
		v := os.Expand(table[k], func(name string) string { return envValue(env, name) })
		kvs = append(kvs, k+"="+v)
	}
	out = overrideEnv(env, kvs)
	return out
}

// buildCaches are the build caches a toolchain locates under HOME by default,
// each with the command that asks the toolchain where the caller's is.
var buildCaches = []struct {
	key  string
	argv []string
}{
	{key: "GOCACHE", argv: []string{"go", "env", "GOCACHE"}},
	{key: "GOMODCACHE", argv: []string{"go", "env", "GOMODCACHE"}},
	{key: "UV_CACHE_DIR", argv: []string{"uv", "cache", "dir"}},
}

// callerBuildCaches resolves, under the caller's own environment base, where
// each toolchain's build cache lives, and returns them as KEY=value entries for
// the suite. Without them a suite compiles against an empty cache under the
// temp HOME: a `go test` that takes seconds against the caller's cache takes
// minutes cold, enough to miss deadlines and blow timeouts (E-1908).
//
// These are caches, not config, so pinning them leaves the isolation goal
// intact: nothing here makes the caller's config or database reachable. A key
// the caller already set is left alone (it survives replaceEnv as-is), and a
// toolchain that is not installed, or cannot answer, is skipped: the suite then
// runs cold, which is slow but still correct.
func callerBuildCaches(base []string) (kvs []string) {
	for _, bc := range buildCaches {
		var out []byte
		var err error
		var dir string

		if hasEnv(base, bc.key) {
			continue
		}
		if _, err = exec.LookPath(bc.argv[0]); err != nil {
			continue
		}
		cmd := exec.Command(bc.argv[0], bc.argv[1:]...)
		cmd.Env = base
		out, err = cmd.Output()
		if err != nil {
			continue
		}
		dir = strings.TrimSpace(string(out))
		if dir == "" {
			continue
		}
		kvs = append(kvs, bc.key+"="+dir)
	}
	return kvs
}

// hasEnv reports whether env sets key to a non-empty value.
func hasEnv(env []string, key string) (has bool) {
	for _, kv := range env {
		v, ok := strings.CutPrefix(kv, key+"=")
		if ok && v != "" {
			has = true
		}
	}
	return has
}

// replaceEnv returns base with any existing HOME / XDG_CONFIG_HOME entries
// dropped and fresh ones appended, so the isolated values win deterministically
// regardless of the platform's duplicate-key resolution.
func replaceEnv(base []string, home, xdg string) (env []string) {
	env = make([]string, 0, len(base)+2)
	for _, kv := range base {
		if strings.HasPrefix(kv, "HOME=") || strings.HasPrefix(kv, "XDG_CONFIG_HOME=") {
			continue
		}
		env = append(env, kv)
	}
	env = append(env, "HOME="+home, "XDG_CONFIG_HOME="+xdg)
	return env
}

// runSetup runs the merged setup steps in order under the isolated env, with cwd
// at the project root. A step that fails to start or exits non-zero aborts the
// run loudly (setup is a precondition, not a test).
func runSetup(steps []string, root dt.DirPath, env []string) (err error) {
	var stderr []byte
	var exit int

	for i, step := range steps {
		_, stderr, exit, err = runShell(step, root, env)
		if err != nil {
			err = NewErr(ErrSetupStep, err, "index", i, "step", step)
			goto end
		}
		if exit != 0 {
			err = NewErr(ErrSetupStep, "index", i, "step", step, "exit", exit, "stderr", tail(stderr))
			goto end
		}
	}
end:
	return err
}

// executorFor gives runChecks the Executor that runs check i: this machine
// under the run's env, or a remote target (E-2756).
type executorFor func(i int, chk verify.Check) (verify.Executor, error)

// localExecutorFor runs each check on this machine. Each check runs as a person
// unless it says otherwise (E-2278): `as = "agent"` layers the synthesized
// agent onto env for that check alone, and `tmux = true` puts that check in the
// fixture pane on the run's private server.
func localExecutorFor(root dt.DirPath, env []string, reportsDir, tmuxDir dt.DirPath) executorFor {
	var pane []string

	return func(i int, chk verify.Check) (x verify.Executor, err error) {
		chkEnv := env
		if chk.As == verify.AsAgent {
			chkEnv = overrideEnv(chkEnv, agentEnv())
		}
		if chk.Tmux {
			if pane == nil {
				pane, err = fixturePaneEnv(env, tmuxDir)
				if err != nil {
					err = NewErr(err, "check", i)
					return nil, err
				}
			}
			chkEnv = overrideEnv(chkEnv, pane)
		}
		x = verify.LocalExecutor{Root: root, Env: chkEnv, ReportsDir: reportsDir}
		return x, nil
	}
}

// runChecks resolves each check's driver and lets it execute the check through
// the Executor execFor gives it — select, invoke, capture the native stream
// (stdout or a per-check report file), and normalize to a CTRF report.
// runChecks owns the per-check report-file naming and the exit-semantics
// guard: a check that exits non-zero without reporting any test failure (a
// build/runner error, not a test failure) aborts loudly. A driver that could
// not start, emit, or parse its stream returns an error that aborts the run.
// Genuine test failures are collected and reported.
func runChecks(checks []verify.Check, execFor executorFor) (results []checkResult, err error) {
	for i, chk := range checks {
		driver, derr := verify.DriverFor(chk)
		if derr != nil {
			err = NewErr(derr, "check", i, "runner", chk.Runner)
			goto end
		}

		x, xerr := execFor(i, chk)
		if xerr != nil {
			err = xerr
			goto end
		}

		// A check with a dir runs there (a nested module or subproject); setup
		// and teardown stay at the root.
		res, rerr := driver.Run(chk, x, fmtCheckReport(i))
		if rerr != nil {
			err = NewErr(rerr, "check", i, "runner", chk.Runner)
			goto end
		}

		// A non-zero exit not explained by any parsed failure is a build or
		// runner error (e.g. a package that failed to compile emits no test
		// events), which must not pass as a clean run.
		if res.Exit != 0 && res.Report.Results.Summary.Failed == 0 {
			err = NewErr(ErrCheckFailedNoResults,
				"check", i, "runner", chk.Runner, "exit", res.Exit, "stderr", tail(res.Stderr))
			goto end
		}
		res.Report.LabelTests(chk.Name)
		results = append(results, checkResult{index: i, label: checkLabel(chk), report: res.Report})
	}
end:
	return results, err
}

// runShell runs cmdStr via `sh -c` with cwd at the project root and the isolated
// env, capturing stdout and stderr. A non-zero process exit is returned as exit
// (with err nil) so callers can distinguish an expected test failure from an
// infrastructure error (err non-nil means the process could not run at all).
func runShell(cmdStr string, root dt.DirPath, env []string) (stdout, stderr []byte, exit int, err error) {
	var outBuf, errBuf bytes.Buffer
	var ee *exec.ExitError

	cmd := exec.Command("sh", "-c", cmdStr)
	cmd.Dir = string(root)
	cmd.Env = env
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf

	err = cmd.Run()
	stdout = outBuf.Bytes()
	stderr = errBuf.Bytes()
	if err != nil && errors.As(err, &ee) {
		exit = ee.ExitCode()
		err = nil
	}
	return stdout, stderr, exit, err
}

// teardown runs the suite's teardown steps (always, mirroring E-1618's shell
// trap), stops the run's private tmux server and removes its directory, and then
// removes the per-run temp dir unless keep is set. The tmux server goes even
// with keep: a kept run dir is for reading, and a server left running outlives
// the run it belonged to. env is passed
// by pointer because it is filled in after teardown is deferred; a nil env means
// isolation never completed, so the steps (which must run isolated) are skipped.
// Teardown failures are reported but never change the run's exit code.
//
// Everything here is NO-REPORT by construction: the run's verdict is already
// decided and none of these failures changes it, so there is nothing for a user
// to weigh in on. The kept-directory line is not a failure at all — it is the
// confirmation --keep was asked for — so it carries no directive either.
func teardown(root dt.DirPath, envp *[]string, steps []string, runDir, tmuxDir dt.DirPath, keep bool) {
	var env []string

	if envp != nil {
		env = *envp
	}
	if env != nil {
		for i, step := range steps {
			_, stderr, exit, err := runShell(step, root, env)
			switch {
			case err != nil:
				refusal.NoReport(
					fmt.Sprintf("endless-go verify: teardown step %d (%q) failed to start: %v", i, step, err),
					"The verdict is unaffected and the isolated HOME is discarded anyway; continue",
				).Command("verify").Print()
			case exit != 0:
				refusal.NoReport(
					fmt.Sprintf("endless-go verify: teardown step %d (%q) exited %d: %s", i, step, exit, tail(stderr)),
					"The verdict is unaffected; fix the teardown step if it is yours",
				).Command("verify").Print()
			}
		}
	}
	killPrivateTmux(tmuxDir)
	if keep {
		refusal.Infof("kept per-run dir: %s", displayPath(string(runDir))).Print()
		return
	}
	if err := runDir.RemoveAll(); err != nil {
		refusal.NoReport(
			fmt.Sprintf("endless-go verify: could not remove per-run dir %s: %v", displayPath(string(runDir)), err),
			"The verdict is unaffected; a temp directory is left behind",
		).Command("verify").Print()
	}
}

// displayPath renders path cwd-relative, else under ~, else unchanged — the
// house convention for user-facing paths (mirrors monitor.displayPath).
func displayPath(path string) (out string) {
	var cwd, home, rel string
	var err error

	out = path
	cwd, err = os.Getwd()
	if err == nil {
		rel, err = filepath.Rel(cwd, path)
		if err == nil && rel != "." && !strings.HasPrefix(rel, "..") {
			out = rel
			goto end
		}
	}
	home, err = os.UserHomeDir()
	if err == nil && home != "" {
		rel, err = filepath.Rel(home, path)
		if err == nil && rel != "." && !strings.HasPrefix(rel, "..") {
			out = filepath.Join("~", rel)
			goto end
		}
	}
end:
	return out
}

// tail trims and caps stderr for error metadata so a huge failing-command dump
// doesn't swamp the message.
func tail(b []byte) (s string) {
	const max = 2000

	s = strings.TrimSpace(string(b))
	if len(s) > max {
		s = "..." + s[len(s)-max:]
	}
	return s
}
