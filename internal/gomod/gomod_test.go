package gomod

import (
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/gomod/gomodtest"
)

func TestPropose(t *testing.T) {
	cases := []struct {
		path, previous string
		incompatible   bool
		want           string
		bump           Bump
	}{
		{gomodtest.LibPath, "v0.3.1", true, "v0.4.0", BumpMinor},
		{gomodtest.LibPath, "v0.3.1", false, "v0.3.2", BumpPatch},
		{gomodtest.LibPath, "v1.2.3", true, "v2.0.0", BumpMajor},
		{gomodtest.LibPath, "v1.2.3", false, "v1.2.4", BumpPatch},
		{gomodtest.LibPath, "", false, "v0.1.0", BumpInitial},
		{gomodtest.LibPath + "/v2", "", false, "v2.0.0", BumpInitial},
	}
	for _, c := range cases {
		got, bump := propose(c.path, c.previous, c.incompatible)
		if got != c.want || bump != c.bump {
			t.Errorf("propose(%q, %q, %v) = %s %s, want %s %s", c.path, c.previous, c.incompatible, got, bump, c.want, c.bump)
		}
	}
}

func TestModulePathFromURL(t *testing.T) {
	cases := map[string]string{
		"https://github.com/acme/lib.git":      "github.com/acme/lib",
		"https://github.com/acme/lib":          "github.com/acme/lib",
		"ssh://git@github.com:22/acme/lib.git": "github.com/acme/lib",
		"git@github.com:acme/lib.git":          "github.com/acme/lib",
		"/srv/git/lib.git":                     "",
	}
	for raw, want := range cases {
		got, ok := modulePathFromURL(raw)
		if got != want || ok != (want != "") {
			t.Errorf("modulePathFromURL(%q) = %q %v, want %q", raw, got, ok, want)
		}
	}
}

func TestNextVersion_NoTagProposesInitial(t *testing.T) {
	f := gomodtest.New(t)
	f.LibModule()
	f.Commit("init")

	p, err := NextVersion(f.Work)
	gomodtest.Must(t, err)
	if p.Proposed != "v0.1.0" || p.Bump != BumpInitial || p.PreviousTag != "" {
		t.Fatalf("got %+v, want v0.1.0 initial with no previous tag", p)
	}
}

func TestNextVersion_IncompatibleProposesMinor(t *testing.T) {
	f := gomodtest.New(t)
	f.LibModule()
	f.Commit("init")
	f.Tag("v0.3.1")
	f.Tag("v0.9.0-rc.1") // a prerelease is never the previous release
	f.Write(f.Work, map[string]string{
		"lib.go":           "package lib\n\nfunc B() {}\n",
		"internal/x/x.go":  "package x\n\nfunc New() {}\n",
		"cmd/tool/main.go": "package main\n\nfunc main() {}\n",
	})
	f.Commit("drop A")

	p, err := NextVersion(f.Work)
	gomodtest.Must(t, err)
	if p.PreviousTag != "v0.3.1" || p.Proposed != "v0.4.0" || p.Bump != BumpMinor {
		t.Fatalf("got %s → %s (%s), want v0.3.1 → v0.4.0 (minor)", p.PreviousTag, p.Proposed, p.Bump)
	}
	if !containsSub(p.Incompatible, "A: removed") {
		t.Errorf("incompatible %q does not report A removed", p.Incompatible)
	}
	if !containsSub(p.Compatible, "B: added") {
		t.Errorf("compatible %q does not report B added", p.Compatible)
	}
	for _, msg := range append(p.Incompatible, p.Compatible...) {
		if strings.Contains(msg, "internal") || strings.Contains(msg, "Exported") {
			t.Errorf("internal or main package reported: %q", msg)
		}
	}
}

func TestNextVersion_DiffsHEADNotTheWorkingTree(t *testing.T) {
	f := gomodtest.New(t)
	f.LibModule()
	f.Commit("init")
	f.Tag("v0.3.1")
	f.Write(f.Work, map[string]string{"lib.go": "package lib\n\nfunc A() {}\n\nfunc B() {}\n"})
	f.Commit("add B")
	f.Write(f.Work, map[string]string{"lib.go": "package lib\n"}) // uncommitted removal of A and B

	p, err := NextVersion(f.Work)
	gomodtest.Must(t, err)
	if p.Proposed != "v0.3.2" || len(p.Incompatible) != 0 || !p.Uncommitted {
		t.Fatalf("got %+v, want a patch from HEAD alone, flagged uncommitted", p)
	}
}

func TestNextVersion_NestedModuleUsesItsPrefix(t *testing.T) {
	f := gomodtest.New(t)
	f.LibModule()
	f.Write(f.Work, map[string]string{
		"dtx/go.mod": "module " + gomodtest.LibPath + "/dtx\n\ngo 1.21\n",
		"dtx/dtx.go": "package dtx\n\nfunc D() {}\n",
	})
	f.Commit("init")
	f.Tag("v0.9.0")
	f.Tag("dtx/v0.2.2")
	f.Write(f.Work, map[string]string{"dtx/dtx.go": "package dtx\n\nfunc D() {}\n\nfunc E() {}\n"})
	f.Commit("add E")

	p, err := NextVersion(filepath.Join(f.Work, "dtx"))
	gomodtest.Must(t, err)
	if p.Dir != "dtx" || p.PreviousTag != "dtx/v0.2.2" || p.Proposed != "v0.2.3" {
		t.Fatalf("got dir %q %s → %s, want dtx dtx/v0.2.2 → v0.2.3", p.Dir, p.PreviousTag, p.Proposed)
	}
}

func TestNextVersion_WarnsOnMinorCrossingWithoutChangingProposal(t *testing.T) {
	f := gomodtest.New(t)
	f.Publish("example.com/dep", "v0.1.0", map[string]string{"dep.go": "package dep\n"})
	f.Publish("example.com/dep", "v0.1.5", map[string]string{"dep.go": "package dep\n"})
	f.Publish("example.com/dep", "v0.2.0", map[string]string{"dep.go": "package dep\n"})
	f.LibModule()
	f.Go(f.Work, "get", "example.com/dep@v0.1.0")
	f.Commit("init")
	f.Tag("v0.3.1")
	f.Go(f.Work, "get", "example.com/dep@v0.2.0")
	f.Commit("raise dep")

	p, err := NextVersion(f.Work)
	gomodtest.Must(t, err)
	want := RequireChange{Path: "example.com/dep", From: "v0.1.0", To: "v0.2.0"}
	if len(p.RequireWarnings) != 1 || p.RequireWarnings[0] != want {
		t.Fatalf("warnings %+v, want [%+v]", p.RequireWarnings, want)
	}
	if p.Proposed != "v0.3.2" {
		t.Fatalf("proposed %s, want the API's own verdict v0.3.2", p.Proposed)
	}

	// A raise inside one 0.X is not a crossing.
	f.Go(f.Work, "get", "example.com/dep@v0.1.0")
	f.Commit("back")
	f.Tag("v0.3.2")
	f.Go(f.Work, "get", "example.com/dep@v0.1.5")
	f.Commit("patch raise")
	p, err = NextVersion(f.Work)
	gomodtest.Must(t, err)
	if len(p.RequireWarnings) != 0 {
		t.Fatalf("warnings %+v for a raise within v0.1, want none", p.RequireWarnings)
	}
}

func TestFloors(t *testing.T) {
	f := gomodtest.New(t)
	f.Publish(gomodtest.LibPath, "v0.1.0", nil)
	f.LibModule()
	f.Commit("init")
	f.Tag("v0.2.0") // tagged on the repository, never on the proxy
	f.Push("v0.2.0")

	root := t.TempDir()
	req := func(module, require string) string {
		return "module " + module + "\n\ngo 1.21\n\nrequire " + require + "\n"
	}
	f.Write(root, map[string]string{
		"a/go.mod":          req("example.com/a", gomodtest.LibPath+" v0.1.0"),
		"b/go.mod":          req("example.com/b", gomodtest.LibPath+" v0.2.0"),
		"c/go.mod":          req("example.com/c", gomodtest.LibPath+"/sub v0.3.0"),
		"d/go.mod":          req("example.com/d", gomodtest.LibPath+" v0.9.0") + "\nreplace " + gomodtest.LibPath + " => ../lib\n",
		"e/go.mod":          req("example.com/e", gomodtest.LibPath+" "+placeholderVersion) + "\nreplace " + gomodtest.LibPath + " => ../lib\n",
		"f/go.mod":          req("example.com/f", "github.com/acme/library v0.1.0"),
		"vendor/v/go.mod":   req("example.com/v", gomodtest.LibPath+" v0.0.1"),
		"g/testdata/go.mod": req("example.com/td", gomodtest.LibPath+" v0.0.1"),
		".hidden/go.mod":    req("example.com/h", gomodtest.LibPath+" v0.0.1"),
		"_skip/go.mod":      req("example.com/u", gomodtest.LibPath+" v0.0.1"),
	})

	floors, err := Floors(FloorsArgs{Module: gomodtest.LibPath, Root: root, RepoURL: f.Origin})
	gomodtest.Must(t, err)

	type row struct {
		gomod, path, version string
		state, upstream      State
	}
	var got []row
	for _, fl := range floors {
		got = append(got, row{fl.GoMod, fl.Path, fl.Version, fl.State, fl.Upstream})
	}
	want := []row{
		{"a/go.mod", gomodtest.LibPath, "v0.1.0", StatePublished, StatePublished},
		{"b/go.mod", gomodtest.LibPath, "v0.2.0", StateTaggedUnresolvable, StateTaggedUnresolvable},
		{"c/go.mod", gomodtest.LibPath + "/sub", "v0.3.0", StateNeverTagged, StateNeverTagged},
		{"d/go.mod", gomodtest.LibPath, "v0.9.0", StateReplaced, StateNeverTagged},
		{"e/go.mod", gomodtest.LibPath, placeholderVersion, StateReplaced, StatePlaceholder},
	}
	if !slices.Equal(got, want) {
		t.Fatalf("floors\n got %+v\nwant %+v", got, want)
	}
	var unpublished []string
	for _, fl := range floors {
		if fl.Unpublished() {
			unpublished = append(unpublished, fl.GoMod)
		}
	}
	if !slices.Equal(unpublished, []string{"b/go.mod", "c/go.mod", "d/go.mod"}) {
		t.Fatalf("unpublished %q, want b, c and d", unpublished)
	}
	if !strings.Contains(floors[2].Detail, "sub/v0.3.0") {
		t.Errorf("nested module's tag should carry its directory: %q", floors[2].Detail)
	}
}

func TestRepoFor(t *testing.T) {
	r := RepoFor(gomodtest.LibPath+"/dtx/v2", "")
	if r.URL != "https://"+gomodtest.LibPath || r.RootPath != gomodtest.LibPath {
		t.Fatalf("got %+v", r)
	}
	if tag := r.tagFor(gomodtest.LibPath+"/dtx/v2", "v2.1.0"); tag != "dtx/v2.1.0" {
		t.Fatalf("tag %q, want dtx/v2.1.0", tag)
	}
	if r := RepoFor("go.example.org/thing", "ssh://mirror/thing"); r.URL != "ssh://mirror/thing" || r.RootPath != "go.example.org/thing" {
		t.Fatalf("got %+v", r)
	}
}

// readyRepo is a released v0.1.0, one compatible change on top, pushed, with
// a test/ module of its own.
func readyRepo(t *testing.T) *gomodtest.Fixture {
	f := gomodtest.New(t)
	f.LibModule()
	f.Write(f.Work, map[string]string{
		"test/go.mod":    "module " + gomodtest.LibPath + "/test\n\ngo 1.21\n",
		"test/a_test.go": "package test\n\nimport \"testing\"\n\nfunc TestOK(t *testing.T) {}\n",
	})
	f.Commit("init")
	f.Tag("v0.1.0")
	f.Push("v0.1.0")
	f.Write(f.Work, map[string]string{"lib.go": "package lib\n\nfunc A() {}\n\nfunc B() {}\n"})
	f.Commit("add B")
	f.Push()
	return f
}

func TestReleaseCheck_Ready(t *testing.T) {
	f := readyRepo(t)

	r, err := ReleaseCheck(ReleaseArgs{Dir: f.Work, Version: "v0.1.1"})
	gomodtest.Must(t, err)
	if !r.Ready || len(r.Failures) != 0 {
		t.Fatalf("not ready: %+v", r.Failures)
	}
	if len(r.Tests) != 2 || !r.Tests[0].Passed || !r.Tests[1].Passed || r.Tests[1].Dir != "test" {
		t.Fatalf("tests %+v, want the module and test/ both passing", r.Tests)
	}
	if r.Proposal == nil || r.Proposal.Proposed != "v0.1.1" || len(r.Warnings) != 0 {
		t.Fatalf("proposal %+v warnings %q", r.Proposal, r.Warnings)
	}

	r, err = ReleaseCheck(ReleaseArgs{Dir: f.Work, Version: "v0.2.0", NoTest: true})
	gomodtest.Must(t, err)
	if !r.Ready || len(r.Tests) != 0 || r.TestsSkipped != "--no-test" {
		t.Fatalf("--no-test: ready %v tests %+v skipped %q", r.Ready, r.Tests, r.TestsSkipped)
	}
	if len(r.Warnings) != 1 || !strings.Contains(r.Warnings[0], "proposes v0.1.1") {
		t.Fatalf("warnings %q, want one naming the v0.1.1 proposal", r.Warnings)
	}
}

func TestReleaseCheck_ListsEveryFailure(t *testing.T) {
	f := readyRepo(t)
	f.Write(f.Work, map[string]string{
		"go.mod": "module " + gomodtest.LibPath + "\n\ngo 1.21\n\nrequire github.com/acme/never v0.1.0\n\nreplace example.com/x => ../x\n",
	})
	f.Commit("unpushed, with a replace and an unpublished require")
	f.Write(f.Work, map[string]string{"stray.txt": "dirty\n"})

	r, err := ReleaseCheck(ReleaseArgs{Dir: f.Work, Version: "v0.1.0"})
	gomodtest.Must(t, err)
	var checks []Check
	for _, fl := range r.Failures {
		if !slices.Contains(checks, fl.Check) {
			checks = append(checks, fl.Check)
		}
	}
	for _, want := range []Check{CheckClean, CheckOrigin, CheckReplace, CheckRequires, CheckTidy, CheckTag, CheckPrevious} {
		if !slices.Contains(checks, want) {
			t.Errorf("no %s failure in %v", want, checks)
		}
	}
	tagFailures := 0
	for _, fl := range r.Failures {
		if fl.Check == CheckTag {
			tagFailures++
		}
	}
	if tagFailures != 2 {
		t.Errorf("%d tag failures, want local and origin", tagFailures)
	}
	if r.Ready || len(r.Tests) != 0 || r.TestsSkipped == "" {
		t.Fatalf("ready %v tests %+v skipped %q: a refused release must not run tests", r.Ready, r.Tests, r.TestsSkipped)
	}
}

func TestReleaseCheck_ModulePathAndVersion(t *testing.T) {
	f := readyRepo(t)
	f.Write(f.Work, map[string]string{"go.mod": "module github.com/acme/other\n\ngo 1.21\n"})
	f.Commit("wrong path")
	f.Push()

	r, err := ReleaseCheck(ReleaseArgs{Dir: f.Work, Version: "0.2", NoTest: true})
	gomodtest.Must(t, err)
	var checks []Check
	for _, fl := range r.Failures {
		checks = append(checks, fl.Check)
	}
	if !slices.Contains(checks, CheckModulePath) || !slices.Contains(checks, CheckVersion) {
		t.Fatalf("failures %v, want module-path and version", checks)
	}

	// From v2 on the path must carry the major suffix.
	r, err = ReleaseCheck(ReleaseArgs{Dir: f.Work, Version: "v2.0.0", NoTest: true})
	gomodtest.Must(t, err)
	found := false
	for _, fl := range r.Failures {
		found = found || (fl.Check == CheckModulePath && strings.Contains(fl.Message, gomodtest.LibPath+"/v2"))
	}
	if !found {
		t.Fatalf("failures %+v, want a module-path failure implying %s/v2", r.Failures, gomodtest.LibPath)
	}
}

func TestReleaseCheck_FailingTestRefuses(t *testing.T) {
	f := readyRepo(t)
	f.Write(f.Work, map[string]string{"lib_test.go": "package lib\n\nimport \"testing\"\n\nfunc TestA(t *testing.T) { t.Fatal(\"no\") }\n"})
	f.Commit("break test")
	f.Push()

	r, err := ReleaseCheck(ReleaseArgs{Dir: f.Work, Version: "v0.1.1"})
	gomodtest.Must(t, err)
	if r.Ready || len(r.Failures) != 1 || r.Failures[0].Check != CheckTest {
		t.Fatalf("failures %+v, want one test failure", r.Failures)
	}
}

func containsSub(list []string, sub string) bool {
	for _, s := range list {
		if strings.Contains(s, sub) {
			return true
		}
	}
	return false
}
