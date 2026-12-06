package verifycmd

import (
	"archive/zip"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/verify"
)

// Values expand against the run's environment as it was before the table, so
// $HOME is the isolated HOME, ${VAR} works, an unset variable is empty, one
// entry cannot see another, and the table replaces an inherited value.
func TestApplySuiteEnv_ExpandsAgainstRunEnv(t *testing.T) {
	base := []string{"HOME=/run/home", "GOPROXY=off", "X=outer"}
	got := applySuiteEnv(base, map[string]string{
		"GOPROXY": "file://$HOME/proxy,${X}",
		"Y":       "$UNSET_IN_RUN|$GOPROXY",
	})
	if v := envValue(got, "GOPROXY"); v != "file:///run/home/proxy,outer" {
		t.Errorf("GOPROXY = %q", v)
	}
	if v := envValue(got, "Y"); v != "|off" {
		t.Errorf("Y = %q, want the pre-table GOPROXY", v)
	}
	if n := len(envValues(got, "GOPROXY=")); n != 1 {
		t.Errorf("GOPROXY appears %d times, want 1", n)
	}
	if out := applySuiteEnv(base, nil); len(out) != len(base) {
		t.Errorf("an empty table changed env: %v", out)
	}
}

// Setup, every check and teardown all run with the suite's env, and $HOME in
// a value is the run's isolated HOME, not the caller's.
func TestRun_SuiteEnvReachesSetupChecksAndTeardown(t *testing.T) {
	marks := t.TempDir()
	enterSuite(t, "E-ENV", `
schema   = 1
task     = "E-ENV"
setup    = ["printf %s \"$PROXY_DIR\" > \"$MARKS/setup\""]
teardown = ["printf %s \"$PROXY_DIR\" > \"$MARKS/teardown\""]

[env]
PROXY_DIR = "$HOME/proxy"
MARKS     = "`+marks+`"

[[check]]
name = "check sees env"
sh   = "test \"$PROXY_DIR\" = \"$HOME/proxy\" && printf %s \"$PROXY_DIR\" > \"$MARKS/check\""
`)
	callerHome := os.Getenv("HOME")

	code, err := run(runOpts{id: "E-ENV", keep: false})
	if err != nil || code != 0 {
		t.Fatalf("run = %d, %v; want 0, nil", code, err)
	}
	for _, step := range []string{"setup", "check", "teardown"} {
		b, err := os.ReadFile(filepath.Join(marks, step))
		if err != nil {
			t.Errorf("%s did not run with env: %v", step, err)
			continue
		}
		got := string(b)
		if !strings.HasSuffix(got, "/home/proxy") || strings.HasPrefix(got, callerHome) {
			t.Errorf("%s saw PROXY_DIR=%q, want the isolated HOME's proxy, not under %s", step, got, callerHome)
		}
	}
}

// A runner-owned key refuses the run before anything executes.
func TestRun_SuiteEnvRefusesReservedKey(t *testing.T) {
	enterSuite(t, "E-ENVBAD", `
schema = 1
task   = "E-ENVBAD"
[env]
ENDLESS_SESSION_ID = "x"
[[check]]
sh = "true"
`)
	_, err := run(runOpts{id: "E-ENVBAD", keep: false})
	if !errors.Is(err, verify.ErrEnvKeyReserved) {
		t.Fatalf("run err = %v, want ErrEnvKeyReserved", err)
	}
}

// writeFileProxy writes a GOPROXY file tree serving example.com/dep v0.1.0.
func writeFileProxy(t *testing.T, proxy string) {
	t.Helper()
	at := filepath.Join(proxy, "example.com", "dep", "@v")
	if err := os.MkdirAll(at, 0o755); err != nil {
		t.Fatal(err)
	}
	mod := "module example.com/dep\n\ngo 1.21\n"
	for name, body := range map[string]string{
		"list":        "v0.1.0\n",
		"v0.1.0.info": `{"Version":"v0.1.0","Time":"2026-01-01T00:00:00Z"}`,
		"v0.1.0.mod":  mod,
	} {
		if err := os.WriteFile(filepath.Join(at, name), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	f, err := os.Create(filepath.Join(at, "v0.1.0.zip"))
	if err != nil {
		t.Fatal(err)
	}
	zw := zip.NewWriter(f)
	for name, body := range map[string]string{
		"example.com/dep@v0.1.0/go.mod": mod,
		"example.com/dep@v0.1.0/dep.go": "package dep\n",
	} {
		w, err := zw.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err = w.Write([]byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err = zw.Close(); err != nil {
		t.Fatal(err)
	}
	if err = f.Close(); err != nil {
		t.Fatal(err)
	}
}

// goModProxySuite is a suite whose setup copies a file proxy from the suite
// directory into the run's isolated HOME, which exists only once the run
// starts, so the go.mod row can resolve through it only when it runs after
// setup and with the env that points GOPROXY there.
func goModProxySuite(id, env string) string {
	return `
schema = 1
task   = "` + id + `"
setup  = ["cp -R \"$ENDLESS_VERIFY_DIR/proxy\" \"$HOME/proxy\""]
` + env + `
[[check]]
name = "the suite's own check"
sh   = "true"
`
}

// writeProxyModule lays out a module requiring example.com/dep v0.1.0, which
// only the file proxy serves, with go.sum made tidy against that proxy.
func writeProxyModule(t *testing.T, root, id string) {
	t.Helper()
	proxy := filepath.Join(root, ".endless", "tasks", id, "proxy")
	writeFileProxy(t, proxy)
	for name, body := range map[string]string{
		"go.mod": "module example.com/m\n\ngo 1.21\n\nrequire example.com/dep v0.1.0\n",
		"m.go":   "package m\n\nimport _ \"example.com/dep\"\n",
	} {
		if err := os.WriteFile(filepath.Join(root, name), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	cmd := exec.Command("go", "mod", "tidy")
	cmd.Dir = root
	// A cache of its own, so the run's cache starts empty and the row can
	// resolve the dependency only through a proxy it can reach.
	cmd.Env = append(os.Environ(), "GOPROXY=file://"+proxy, "GOWORK=off", "GOMODCACHE="+t.TempDir())
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("go mod tidy against the fixture proxy: %v\n%s", err, out)
	}
}

// enterGoProxySuite is enterGoSuite with a module cache of the test's own,
// writable so t.TempDir can remove it.
func enterGoProxySuite(t *testing.T, id, body string) (root string) {
	t.Helper()
	root = enterGoSuite(t, id)
	if err := os.WriteFile(filepath.Join(root, ".endless", "tasks", id, "verify.toml"), []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GOFLAGS", "-modcacherw")
	writeProxyModule(t, root, id)
	t.Setenv("GOMODCACHE", t.TempDir())
	return root
}

// The go.mod row runs after setup with the suite's env: a module requiring a
// version only a setup-built file GOPROXY serves passes when env points
// GOPROXY there, and the row still comes first in the report.
func TestRun_GoModRowUsesSuiteEnvAfterSetup(t *testing.T) {
	enterGoProxySuite(t, "E-PROXY", goModProxySuite("E-PROXY",
		"[env]\nGOPROXY = \"file://$HOME/proxy\"\n"))

	code, err := run(runOpts{id: "E-PROXY", keep: false})
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	tests := readOnlyReport(t, "E-PROXY").Results.Tests
	if len(tests) != 2 || tests[0].Name != goModCheckLabel || tests[1].Name != "the suite's own check" {
		t.Fatalf("tests = %+v, want the go.mod row first, then the suite's own check", tests)
	}
	if tests[0].Status != verify.StatusPassed || code != 0 {
		t.Errorf("go.mod row = %s (exit %d), want passed:\n%s", tests[0].Status, code, tests[0].Message)
	}
}

// Without the env entry the same row cannot reach the proxy and fails.
func TestRun_GoModRowFailsWithoutSuiteEnv(t *testing.T) {
	enterGoProxySuite(t, "E-NOPROXY", goModProxySuite("E-NOPROXY", ""))

	code, err := run(runOpts{id: "E-NOPROXY", keep: false})
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	tests := readOnlyReport(t, "E-NOPROXY").Results.Tests
	if len(tests) == 0 || tests[0].Name != goModCheckLabel || tests[0].Status != verify.StatusFailed || code != 1 {
		t.Fatalf("tests = %+v (exit %d), want a failed go.mod row first", tests, code)
	}
}
