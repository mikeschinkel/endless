package gomod

import (
	"bytes"
	"fmt"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"golang.org/x/mod/module"
	"golang.org/x/mod/semver"
)

// Check names one release-check rule; a Failure carries the one that refused.
type Check string

const (
	CheckVersion    Check = "version"
	CheckClean      Check = "clean"
	CheckOrigin     Check = "origin"
	CheckModulePath Check = "module-path"
	CheckReplace    Check = "replace"
	CheckRequires   Check = "requires"
	CheckTidy       Check = "tidy"
	CheckTag        Check = "tag"
	CheckPrevious   Check = "previous"
	CheckProposal   Check = "next-version"
	CheckTest       Check = "test"
)

// Failure is one reason the release is not ready.
type Failure struct {
	Check   Check  `json:"check"`
	Message string `json:"message"`
	Detail  string `json:"detail,omitempty"`
}

// TestRun is one `go test ./...` release-check ran.
type TestRun struct {
	Dir    string `json:"dir"`
	Passed bool   `json:"passed"`
}

// Readiness is ReleaseCheck's answer. Ready is true only when Failures is
// empty.
type Readiness struct {
	Module   string    `json:"module"`
	Dir      string    `json:"dir"`
	Version  string    `json:"version"`
	Tag      string    `json:"tag"`
	Ready    bool      `json:"ready"`
	Failures []Failure `json:"failures"`
	Warnings []string  `json:"warnings"`
	Proposal *Proposal `json:"proposal,omitempty"`
	// Tests is empty when --no-test was given, or when an earlier check
	// failed: a release that is refused anyway is not worth a test run.
	Tests        []TestRun `json:"tests"`
	TestsSkipped string    `json:"tests_skipped,omitempty"`
}

// ReleaseArgs is what ReleaseCheck checks.
type ReleaseArgs struct {
	Dir     string
	Version string
	NoTest  bool
}

// ReleaseCheck decides whether the module in args.Dir is ready to be tagged
// args.Version. It lists every failure rather than stopping at the first, so
// one run says everything that needs fixing.
//
// It reads origin with git ls-remote and never fetches, so running it moves
// no ref. The tag the Release workflow pushes goes to origin, so origin's
// default branch is what the tagged commit must match: a HEAD that differs
// would tag something other than what was tested here.
//
// The error is for when the checks could not be run at all; a release that
// is not ready returns a Readiness with Ready false and a nil error.
func ReleaseCheck(args ReleaseArgs) (r *Readiness, err error) {
	var m *Module
	var origin map[string]string
	var head, status, previous string
	var oerr error

	m, err = Locate(args.Dir)
	if err != nil {
		goto end
	}
	r = &Readiness{Module: m.Path, Dir: m.RelDir, Version: args.Version, Tag: m.Tag(args.Version),
		Failures: []Failure{}, Warnings: []string{}, Tests: []TestRun{}}

	if !isRelease(args.Version) {
		r.fail(CheckVersion, fmt.Sprintf("%q is not a release version: want vMAJOR.MINOR.PATCH", args.Version), "")
	}

	status, err = git(m.RepoRoot, "status", "--porcelain")
	if err != nil {
		goto end
	}
	if status != "" {
		r.fail(CheckClean, "the worktree has uncommitted changes", status)
	}

	head, err = git(m.RepoRoot, "rev-parse", "HEAD")
	if err != nil {
		goto end
	}
	origin, oerr = lsRemote(m.RepoRoot, "origin")
	switch {
	case oerr != nil:
		r.fail(CheckOrigin, "origin could not be read", oerr.Error())
	case origin["HEAD"] == "":
		r.fail(CheckOrigin, "origin reports no default branch (HEAD)", "")
	case origin["HEAD"] != head:
		r.fail(CheckOrigin, fmt.Sprintf("HEAD %s is not origin's default branch %s", short(head), short(origin["HEAD"])),
			"push, or pull, so the commit being released is the one origin holds")
	}

	r.checkModulePath(m, args.Version)

	for _, rep := range m.file.Replace {
		r.fail(CheckReplace, fmt.Sprintf("go.mod replaces %s with %s", versioned(rep.Old), versioned(rep.New)), "")
	}

	err = r.checkRequires(m)
	if err != nil {
		goto end
	}

	r.checkTidy(m)

	if isRelease(args.Version) {
		if _, terr := git(m.RepoRoot, "rev-parse", "-q", "--verify", "refs/tags/"+r.Tag); terr == nil {
			r.fail(CheckTag, fmt.Sprintf("tag %s already exists locally", r.Tag), "")
		}
		if oerr == nil && origin["refs/tags/"+r.Tag] != "" {
			r.fail(CheckTag, fmt.Sprintf("tag %s already exists on origin", r.Tag), "")
		}
	}

	previous, err = m.PreviousVersion()
	if err != nil {
		goto end
	}
	if isRelease(args.Version) && previous != "" && semver.Compare(args.Version, previous) <= 0 {
		r.fail(CheckPrevious, fmt.Sprintf("%s is not above the previous release %s", args.Version, m.Tag(previous)), "")
	}

	r.Proposal, err = NextVersion(m.Dir)
	if err != nil {
		r.fail(CheckProposal, "the next version could not be proposed", err.Error())
		err = nil
	}
	if r.Proposal != nil && r.Proposal.Proposed != args.Version {
		r.Warnings = append(r.Warnings, fmt.Sprintf("next-version proposes %s (%s), not %s", r.Proposal.Proposed, r.Proposal.Bump, args.Version))
	}

	switch {
	case args.NoTest:
		r.TestsSkipped = "--no-test"
	case len(r.Failures) > 0:
		r.TestsSkipped = "an earlier check failed"
	default:
		r.runTests(m)
	}
	r.Ready = len(r.Failures) == 0
end:
	if err != nil {
		r = nil
	}
	return r, err
}

func (r *Readiness) fail(check Check, message, detail string) {
	r.Failures = append(r.Failures, Failure{Check: check, Message: message, Detail: detail})
}

// checkModulePath compares the go.mod's module path with the one origin's URL
// and the module's directory imply, with the /vN suffix version needs from v2
// on. A mismatch means the tag would publish a module nobody can fetch under
// the path it declares.
func (r *Readiness) checkModulePath(m *Module, version string) {
	raw, err := git(m.RepoRoot, "config", "--get", "remote.origin.url")
	if err != nil {
		r.fail(CheckModulePath, "origin has no URL to derive the module path from", "")
		return
	}
	want, ok := modulePathFromURL(raw)
	if !ok {
		r.fail(CheckModulePath, fmt.Sprintf("origin's URL %q does not name a host and path", raw), "")
		return
	}
	if m.RelDir != "" {
		want += "/" + m.RelDir
	}
	if major := semver.Major(version); isRelease(version) && major != "v0" && major != "v1" {
		want += "/" + major
	}
	if m.Path != want {
		r.fail(CheckModulePath, fmt.Sprintf("go.mod declares %s; origin and directory imply %s", m.Path, want), "")
	}
}

// modulePathFromURL turns a git remote URL into the module path it hosts:
// https://host/owner/name.git, ssh://git@host/owner/name and
// git@host:owner/name all become host/owner/name.
func modulePathFromURL(raw string) (path string, ok bool) {
	var host, rest string

	if u, err := url.Parse(raw); err == nil && u.Scheme != "" && u.Host != "" {
		host, rest = u.Hostname(), u.Path
	} else if at, colon := strings.Index(raw, "@"), strings.Index(raw, ":"); colon > at && !strings.Contains(raw[:colon], "/") {
		host, rest = raw[at+1:colon], raw[colon+1:]
	}
	rest = strings.TrimSuffix(strings.Trim(rest, "/"), ".git")
	if host == "" || rest == "" {
		goto end
	}
	path, ok = host+"/"+rest, true
end:
	return path, ok
}

// checkRequires refuses any require the module proxy does not resolve. A
// release whose go.mod needs an unpublished version cannot be built by anyone
// who fetches it.
func (r *Readiness) checkRequires(m *Module) (err error) {
	var mods []module.Version
	var missing map[string]string

	for _, req := range m.file.Require {
		mods = append(mods, req.Mod)
	}
	missing, err = resolve(mods)
	if err != nil {
		goto end
	}
	for _, mod := range mods {
		if reason := missing[mod.Path+"@"+mod.Version]; reason != "" {
			r.fail(CheckRequires, fmt.Sprintf("require %s@%s is not published", mod.Path, mod.Version), reason)
		}
	}
end:
	return err
}

// checkTidy runs `go mod tidy -diff` with GOWORK=off: the go.mod and go.sum a
// tag publishes must be the ones the module would tidy to on its own.
func (r *Readiness) checkTidy(m *Module) {
	out, err := goCmd(m.Dir, "mod", "tidy", "-diff")
	if err != nil {
		r.fail(CheckTidy, "go mod tidy -diff reports changes", out)
	}
}

// runTests runs `go test ./...` with GOWORK=off in the module, and in its
// test/ directory when that holds a module of its own — the layout that keeps
// test-only requires out of the published go.mod.
func (r *Readiness) runTests(m *Module) {
	dirs := []string{m.Dir}
	if _, err := os.Stat(filepath.Join(m.Dir, "test", "go.mod")); err == nil {
		dirs = append(dirs, filepath.Join(m.Dir, "test"))
	}
	for _, dir := range dirs {
		rel, _ := filepath.Rel(m.RepoRoot, dir)
		out, err := goCmd(dir, "test", "./...")
		r.Tests = append(r.Tests, TestRun{Dir: filepath.ToSlash(rel), Passed: err == nil})
		if err != nil {
			r.fail(CheckTest, fmt.Sprintf("go test ./... failed in %s", filepath.ToSlash(rel)), out)
		}
	}
}

// goCmd runs the go command in dir with GOWORK=off, returning its combined
// output.
func goCmd(dir string, args ...string) (out string, err error) {
	var buf bytes.Buffer

	cmd := exec.Command("go", args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "GOWORK=off")
	cmd.Stdout = &buf
	cmd.Stderr = &buf
	err = cmd.Run()
	return strings.TrimSpace(buf.String()), err
}

func versioned(v module.Version) string {
	if v.Version == "" {
		return v.Path
	}
	return v.Path + "@" + v.Version
}

func short(sha string) string {
	if len(sha) > 12 {
		return sha[:12]
	}
	return sha
}
