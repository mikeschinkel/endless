package gomodcmd

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/gomod/gomodtest"
)

// endlessGo is this tree's endless-go, built once for the package: the
// commands exit the process on a refusal, so the exit codes and the split
// between stdout and stderr are only observable from outside it.
var endlessGo string

func TestMain(m *testing.M) {
	dir, err := os.MkdirTemp("", "gomodcmd-test-*")
	if err != nil {
		fmt.Println(err)
		os.Exit(1)
	}
	endlessGo = filepath.Join(dir, "endless-go")
	if out, err := exec.Command("go", "build", "-o", endlessGo, "../../cmd/endless-go").CombinedOutput(); err != nil {
		fmt.Printf("building endless-go: %v\n%s", err, out)
		os.Exit(1)
	}
	code := m.Run()
	_ = os.RemoveAll(dir)
	os.Exit(code)
}

type result struct {
	stdout, stderr string
	code           int
}

func run(t *testing.T, dir string, args ...string) result {
	t.Helper()
	var stdout, stderr bytes.Buffer
	cmd := exec.Command(endlessGo, append([]string{"gomod"}, args...)...)
	cmd.Dir = dir
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	err := cmd.Run()
	r := result{stdout: stdout.String(), stderr: stderr.String()}
	var ee *exec.ExitError
	switch {
	case errors.As(err, &ee):
		r.code = ee.ExitCode()
	case err != nil:
		t.Fatal(err)
	}
	return r
}

func expect(t *testing.T, what, text string, subs ...string) {
	t.Helper()
	for _, s := range subs {
		if !strings.Contains(text, s) {
			t.Errorf("%s: missing %q in:\n%s", what, s, text)
		}
	}
}

func expectCode(t *testing.T, what string, r result, code int) {
	t.Helper()
	if r.code != code {
		t.Fatalf("%s: exit %d, want %d\nstdout:\n%s\nstderr:\n%s", what, r.code, code, r.stdout, r.stderr)
	}
}

func TestUsage(t *testing.T) {
	r := run(t, ".", "--help")
	expectCode(t, "gomod --help", r, 0)
	expect(t, "gomod --help", r.stdout,
		"next-version [DIR] [--json]",
		"floors MODULE [--root DIR] [--repo URL] [--json]",
		"release-check [DIR] --version vX.Y.Z [--no-test] [--json]")

	out, err := exec.Command(endlessGo, "--help").CombinedOutput()
	gomodtest.Must(t, err)
	expect(t, "endless-go --help", string(out), "gomod          next-version|floors|release-check")

	expectCode(t, "an unknown command", run(t, ".", "bogus"), 2)
}

func TestNextVersion(t *testing.T) {
	f := gomodtest.New(t)
	f.LibModule()
	f.Commit("init")
	f.Tag("v0.3.1")

	r := run(t, f.Work, "next-version")
	expectCode(t, "next-version", r, 0)
	expect(t, "an unchanged API", r.stdout, gomodtest.LibPath+": v0.3.1 → HEAD", "Proposed: v0.3.2 (patch)")

	f.Write(f.Work, map[string]string{"lib.go": "package lib\n\nfunc B() {}\n"})
	f.Commit("drop A")
	// DIR after a flag and a flag after DIR both parse.
	r = run(t, ".", "next-version", f.Work, "--json")
	expectCode(t, "next-version DIR --json", r, 0)
	expect(t, "--json", r.stdout, `"A: removed"`, `"B: added"`, `"proposed": "v0.4.0"`, `"bump": "minor"`)
	r = run(t, ".", "next-version", "--json", f.Work)
	expect(t, "--json DIR", r.stdout, `"proposed": "v0.4.0"`)

	expectCode(t, "two DIRs", run(t, ".", "next-version", f.Work, f.Work), 2)
	r = run(t, t.TempDir(), "next-version")
	expectCode(t, "a DIR with no go.mod", r, 1)
	expect(t, "a DIR with no go.mod", r.stderr, "holds no readable go.mod")
}

func TestFloors(t *testing.T) {
	f := gomodtest.New(t)
	f.Publish(gomodtest.LibPath, "v0.1.0", nil)
	f.LibModule()
	f.Commit("init")
	f.Tag("v0.5.0")
	f.Push("v0.5.0")

	root := t.TempDir()
	req := func(name, require, extra string) {
		f.Write(root, map[string]string{name + "/go.mod": "module example.com/" + name +
			"\n\ngo 1.21\n\nrequire " + require + "\n" + extra})
	}
	req("a", gomodtest.LibPath+" v0.1.0", "")
	req("b", gomodtest.LibPath+" v0.5.0", "")
	req("c", gomodtest.LibPath+"/sub v0.3.0", "")
	req("d", gomodtest.LibPath+" v0.9.0", "replace "+gomodtest.LibPath+" => ../lib\n")

	r := run(t, root, "floors", gomodtest.LibPath)
	expectCode(t, "unpublished floors", r, 1)
	expect(t, "the refusal", r.stderr, "3 of 4 requires of "+gomodtest.LibPath+" are not published")
	table := regexp.MustCompile(` +`).ReplaceAllString(r.stdout, " ")
	expect(t, "the table", table,
		"example.com/a a/go.mod "+gomodtest.LibPath+" v0.1.0 published",
		"example.com/b b/go.mod "+gomodtest.LibPath+" v0.5.0 tagged-not-resolvable",
		"example.com/c c/go.mod "+gomodtest.LibPath+"/sub v0.3.0 never-tagged",
		"example.com/d d/go.mod "+gomodtest.LibPath+" v0.9.0 replaced; never-tagged")

	r = run(t, ".", "floors", gomodtest.LibPath, "--root", root, "--repo", f.Origin, "--json")
	expectCode(t, "floors --json", r, 1)
	expect(t, "floors --json", r.stdout, `"state": "replaced"`, `"upstream": "never-tagged"`)

	for _, d := range []string{"b", "c", "d"} {
		gomodtest.Must(t, os.RemoveAll(filepath.Join(root, d)))
	}
	expectCode(t, "all published", run(t, root, "floors", gomodtest.LibPath), 0)
	expectCode(t, "no MODULE", run(t, root, "floors"), 2)
}

func TestReleaseCheck(t *testing.T) {
	f := gomodtest.New(t)
	f.LibModule()
	f.Commit("init")
	f.Tag("v0.1.0")
	f.Push("v0.1.0")

	r := run(t, f.Work, "release-check", "--version", "v0.1.1")
	expectCode(t, "a ready release", r, 0)
	expect(t, "a ready release", r.stdout, "Ready: v0.1.1 can be released", "go test ./... in (module root): passed")

	r = run(t, f.Work, "release-check", "--version", "v0.2.0", "--no-test", "--json")
	expectCode(t, "--no-test", r, 0)
	expect(t, "--no-test", r.stdout, `"tests_skipped": "--no-test"`, `"ready": true`, "next-version proposes v0.1.1")

	f.Write(f.Work, map[string]string{"stray.txt": "dirty\n"})
	r = run(t, f.Work, "release-check", "--version", "v0.1.0")
	expectCode(t, "an unready release", r, 1)
	expect(t, "an unready release", r.stdout, "[clean]", "[tag] tag v0.1.0 already exists locally",
		"[tag] tag v0.1.0 already exists on origin", "[previous]", "Tests skipped: an earlier check failed")
	expect(t, "the refusal", r.stderr, "v0.1.0 is not ready to release")

	expectCode(t, "a missing --version", run(t, f.Work, "release-check"), 2)
}
