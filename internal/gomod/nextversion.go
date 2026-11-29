package gomod

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/exp/apidiff"
	"golang.org/x/mod/modfile"
	"golang.org/x/mod/semver"
	"golang.org/x/tools/go/packages"
)

// Proposal is NextVersion's answer.
type Proposal struct {
	Module string `json:"module"`
	// Dir is the module's directory relative to its repository root; "" at the
	// root.
	Dir string `json:"dir"`
	// PreviousTag is the tag diffed against, or "" when there is none.
	PreviousTag     string   `json:"previous_tag"`
	PreviousVersion string   `json:"previous_version"`
	Incompatible    []string `json:"incompatible"`
	Compatible      []string `json:"compatible"`
	Proposed        string   `json:"proposed"`
	Bump            Bump     `json:"bump"`
	// RequireWarnings are requires whose version crossed a 0.X boundary between
	// PreviousTag and HEAD. They never change Proposed: the verdict comes from
	// this module's own API alone.
	RequireWarnings []RequireChange `json:"require_warnings"`
	// Uncommitted is true when the module's directory has changes HEAD does not
	// hold. They are not part of the diff.
	Uncommitted bool `json:"uncommitted"`
}

// RequireChange is one require whose version moved between two go.mod files.
type RequireChange struct {
	Path string `json:"path"`
	From string `json:"from"`
	To   string `json:"to"`
}

// NextVersion proposes the next version of the module in dir.
//
// Both sides are read from git, not from the working tree: the previous tag
// and HEAD are each extracted whole to a temporary directory and loaded there
// with GOWORK=off, so a workspace or an uncommitted edit cannot make the diff
// describe something that will never be tagged. The whole repository is
// extracted, not only the module's directory, because a module may reach
// outside itself (a replace to a sibling directory). The rest of the caller's
// environment passes through, GOEXPERIMENT and GOFLAGS included, since those
// decide what compiles.
func NextVersion(dir string) (p *Proposal, err error) {
	var m *Module
	var oldRoot, newRoot string
	var oldMod, newMod *apidiff.Module
	var status string
	var incompatible bool

	m, err = Locate(dir)
	if err != nil {
		goto end
	}
	p = &Proposal{Module: m.Path, Dir: m.RelDir, Incompatible: []string{}, Compatible: []string{}, RequireWarnings: []RequireChange{}}

	status, err = git(m.RepoRoot, "status", "--porcelain", "--", m.Dir)
	if err != nil {
		goto end
	}
	p.Uncommitted = status != ""

	p.PreviousVersion, err = m.PreviousVersion()
	if err != nil {
		goto end
	}
	if p.PreviousVersion == "" {
		p.Proposed, p.Bump = propose(m.Path, "", false)
		goto end
	}
	p.PreviousTag = m.Tag(p.PreviousVersion)

	oldRoot, err = extract(m.RepoRoot, "refs/tags/"+p.PreviousTag)
	if err != nil {
		goto end
	}
	defer func() { _ = os.RemoveAll(oldRoot) }()
	newRoot, err = extract(m.RepoRoot, "HEAD")
	if err != nil {
		goto end
	}
	defer func() { _ = os.RemoveAll(newRoot) }()

	oldMod, err = loadModule(filepath.Join(oldRoot, filepath.FromSlash(m.RelDir)))
	if err != nil {
		err = fmt.Errorf("loading %s at %s: %w", m.Path, p.PreviousTag, err)
		goto end
	}
	newMod, err = loadModule(filepath.Join(newRoot, filepath.FromSlash(m.RelDir)))
	if err != nil {
		err = fmt.Errorf("loading %s at HEAD: %w", m.Path, err)
		goto end
	}
	for _, c := range apidiff.ModuleChanges(oldMod, newMod).Changes {
		if c.Compatible {
			p.Compatible = append(p.Compatible, c.Message)
			continue
		}
		p.Incompatible = append(p.Incompatible, c.Message)
		incompatible = true
	}
	p.Proposed, p.Bump = propose(m.Path, p.PreviousVersion, incompatible)

	p.RequireWarnings, err = minorCrossings(
		filepath.Join(oldRoot, filepath.FromSlash(m.RelDir), "go.mod"),
		filepath.Join(newRoot, filepath.FromSlash(m.RelDir), "go.mod"),
	)
end:
	if err != nil {
		p = nil
	}
	return p, err
}

// loadModule loads the importable API of the module in dir, as `apidiff -m`
// does: every package of the module, less its internal packages (nobody
// outside can import them) and its main packages (nobody can import those at
// all).
func loadModule(dir string) (m *apidiff.Module, err error) {
	var loaded []*packages.Package
	var errs []error

	cfg := &packages.Config{
		Dir:  dir,
		Env:  append(os.Environ(), "GOWORK=off"),
		Mode: packages.NeedName | packages.NeedTypes | packages.NeedModule,
	}
	loaded, err = packages.Load(cfg, "./...")
	if err != nil {
		goto end
	}
	if len(loaded) == 0 || loaded[0].Module == nil {
		err = fmt.Errorf("found no packages in %s", dir)
		goto end
	}
	m = &apidiff.Module{Path: loaded[0].Module.Path}
	for _, pkg := range loaded {
		for _, e := range pkg.Errors {
			errs = append(errs, e)
		}
		if len(pkg.Errors) > 0 || pkg.Name == "main" || isInternal(pkg.PkgPath, m.Path) {
			continue
		}
		m.Packages = append(m.Packages, pkg.Types)
	}
	if len(errs) > 0 {
		err = errors.Join(errs...)
		goto end
	}
end:
	if err != nil {
		m = nil
	}
	return m, err
}

// isInternal reports whether pkgPath is an internal package of modulePath.
func isInternal(pkgPath, modulePath string) bool {
	rel := "/" + strings.TrimPrefix(strings.TrimPrefix(pkgPath, modulePath), "/") + "/"
	return strings.Contains(rel, "/internal/")
}

// minorCrossings lists every require present in both go.mod files whose
// version moved across a 0.X boundary: from v0.X.* to anything with a
// different major.minor. Under 0.X.Y the minor is the incompatible digit, so
// that is the raise a dependent may feel. Added and removed requires are not
// crossings.
func minorCrossings(oldGoMod, newGoMod string) (changes []RequireChange, err error) {
	var oldF, newF *modfile.File

	changes = []RequireChange{}
	oldF, err = parseGoMod(oldGoMod)
	if err != nil {
		goto end
	}
	newF, err = parseGoMod(newGoMod)
	if err != nil {
		goto end
	}
	{
		before := make(map[string]string, len(oldF.Require))
		for _, r := range oldF.Require {
			before[r.Mod.Path] = r.Mod.Version
		}
		for _, r := range newF.Require {
			from, ok := before[r.Mod.Path]
			if !ok || semver.Major(from) != "v0" {
				continue
			}
			if semver.MajorMinor(from) == semver.MajorMinor(r.Mod.Version) {
				continue
			}
			changes = append(changes, RequireChange{Path: r.Mod.Path, From: from, To: r.Mod.Version})
		}
	}
end:
	return changes, err
}

func parseGoMod(file string) (f *modfile.File, err error) {
	var data []byte

	data, err = os.ReadFile(file)
	if err != nil {
		goto end
	}
	f, err = modfile.Parse(file, data, nil)
end:
	return f, err
}
