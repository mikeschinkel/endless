// Package gomod holds the logic behind `endless-go gomod` (E-2445): the checks
// a Go module's release needs, written once for any Go repository rather than
// as one repository's shell recipes.
//
//   - NextVersion proposes a module's next version from the API diff between
//     its previous tag and HEAD.
//   - Floors reports which modules under a directory require a given module,
//     at what version, and whether each version is published.
//   - ReleaseCheck refuses a release that is not ready to be tagged.
//
// Nothing here creates a tag, pushes or starts a release. Those are the user's.
//
// # Tags
//
// A module's tags are found by directory prefix, the convention the go command
// itself resolves: vX.Y.Z for the module at the repository root, <dir>/vX.Y.Z
// for a module nested at <dir>. Only release tags count — a prerelease or a
// tag that is not canonical semver is not a "previous release" to diff
// against. The major-subdirectory layout (a v2 module kept in ./v2) is not
// supported: its tags carry no v2/ prefix, and this would look for one.
package gomod

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/mod/modfile"
	"golang.org/x/mod/module"
	"golang.org/x/mod/semver"
)

// Module is one module located on disk inside its git repository.
type Module struct {
	// Path is the module path its go.mod declares.
	Path string `json:"path"`
	// Dir is the module's absolute directory.
	Dir string `json:"dir"`
	// RepoRoot is the absolute top level of the enclosing git repository.
	RepoRoot string `json:"repo_root"`
	// RelDir is Dir relative to RepoRoot, slash-separated; "" at the root.
	RelDir string `json:"rel_dir"`

	file *modfile.File
}

// TagPrefix is what precedes vX.Y.Z in this module's tags.
func (m *Module) TagPrefix() string {
	if m.RelDir == "" {
		return ""
	}
	return m.RelDir + "/"
}

// Tag is the tag that releases version of this module.
func (m *Module) Tag(version string) string {
	return m.TagPrefix() + version
}

// Locate reads the module whose go.mod is in dir.
func Locate(dir string) (m *Module, err error) {
	var data []byte
	var top, rel string

	m = &Module{}
	m.Dir, err = realDir(dir)
	if err != nil {
		goto end
	}
	data, err = os.ReadFile(filepath.Join(m.Dir, "go.mod"))
	if err != nil {
		err = fmt.Errorf("%s holds no readable go.mod: %w", m.Dir, err)
		goto end
	}
	m.file, err = modfile.Parse(filepath.Join(m.Dir, "go.mod"), data, nil)
	if err != nil {
		goto end
	}
	if m.file.Module == nil {
		err = fmt.Errorf("%s/go.mod declares no module", m.Dir)
		goto end
	}
	m.Path = m.file.Module.Mod.Path
	top, err = git(m.Dir, "rev-parse", "--show-toplevel")
	if err != nil {
		err = fmt.Errorf("%s is not inside a git repository: %w", m.Dir, err)
		goto end
	}
	m.RepoRoot, err = realDir(top)
	if err != nil {
		goto end
	}
	rel, err = filepath.Rel(m.RepoRoot, m.Dir)
	if err != nil {
		goto end
	}
	m.RelDir = filepath.ToSlash(rel)
	if m.RelDir == "." {
		m.RelDir = ""
	}
end:
	if err != nil {
		m = nil
	}
	return m, err
}

// realDir is dir made absolute with symlinks resolved, so that two spellings
// of one directory (macOS's /tmp and /private/tmp) compare equal.
func realDir(dir string) (real string, err error) {
	real, err = filepath.Abs(dir)
	if err != nil {
		goto end
	}
	real, err = filepath.EvalSymlinks(real)
end:
	return real, err
}

// PreviousVersion is the highest release version tagged for m, or "" when the
// module has never been tagged.
func (m *Module) PreviousVersion() (version string, err error) {
	var out string

	out, err = git(m.RepoRoot, "tag", "--list", m.TagPrefix()+"v*")
	if err != nil {
		goto end
	}
	for tag := range strings.SplitSeq(out, "\n") {
		v := strings.TrimPrefix(tag, m.TagPrefix())
		if !isRelease(v) {
			continue
		}
		if version == "" || semver.Compare(v, version) > 0 {
			version = v
		}
	}
end:
	return version, err
}

// isRelease reports whether v is a canonical vX.Y.Z with no prerelease or
// build suffix.
func isRelease(v string) bool {
	return semver.IsValid(v) && semver.Canonical(v) == v && semver.Prerelease(v) == ""
}

// Bump names how a proposal moves from the previous version.
type Bump string

const (
	BumpInitial Bump = "initial"
	BumpPatch   Bump = "patch"
	BumpMinor   Bump = "minor"
	BumpMajor   Bump = "major"
)

// propose is the verdict rule (Gomion's SuggestNextVersions): any
// incompatible change is a minor bump on v0 and a major bump on v1+,
// everything else a patch. A module never tagged starts at v0.1.0 — or at
// vN.0.0 when its path already carries a /vN major suffix, since a v2 path
// cannot be released as v0.
func propose(modulePath, previous string, incompatible bool) (next string, bump Bump) {
	var major, minor, patch int

	if previous == "" {
		next, bump = "v0.1.0", BumpInitial
		_, pathMajor, ok := module.SplitPathVersion(modulePath)
		if ok && pathMajor != "" {
			next = strings.TrimPrefix(pathMajor, "/") + ".0.0"
		}
		goto end
	}
	_, _ = fmt.Sscanf(previous, "v%d.%d.%d", &major, &minor, &patch)
	switch {
	case incompatible && major == 0:
		next, bump = fmt.Sprintf("v0.%d.0", minor+1), BumpMinor
	case incompatible:
		next, bump = fmt.Sprintf("v%d.0.0", major+1), BumpMajor
	default:
		next, bump = fmt.Sprintf("v%d.%d.%d", major, minor, patch+1), BumpPatch
	}
end:
	return next, bump
}
