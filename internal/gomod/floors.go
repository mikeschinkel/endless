package gomod

import (
	"io/fs"
	"path/filepath"
	"sort"
	"strings"

	"golang.org/x/mod/modfile"
	"golang.org/x/mod/module"
)

// Floor is one go.mod's require of the module being asked about, or of one of
// the modules nested under its path.
type Floor struct {
	// Requirer is the module path of the go.mod that holds the require.
	Requirer string `json:"requirer"`
	// GoMod is that go.mod, relative to the scanned root.
	GoMod   string `json:"go_mod"`
	Path    string `json:"path"`
	Version string `json:"version"`
	// State is StateReplaced when the requiring go.mod replaces the require,
	// else the same as Upstream.
	State State `json:"state"`
	// Upstream is whether the version is published, replaced or not. A replace
	// works only inside the module that declares it: whoever requires that
	// module ignores its replaces and needs the version itself. So a replaced
	// floor on a version never published still breaks every consumer.
	Upstream State `json:"upstream"`
	// Replacement is what the require is replaced with, when it is.
	Replacement string `json:"replacement,omitempty"`
	Detail      string `json:"detail,omitempty"`
	Indirect    bool   `json:"indirect"`
}

// Unpublished reports whether f's version is one nobody else can build
// against — replaced locally or not.
func (f Floor) Unpublished() bool {
	return f.Upstream.Unpublished()
}

// FloorsArgs is what Floors scans for.
type FloorsArgs struct {
	// Module is the module path asked about. A require of it, or of any module
	// whose path is under it, is a floor.
	Module string
	// Root is the directory scanned for go.mod files.
	Root string
	// RepoURL replaces the repository URL guessed from Module (see RepoFor).
	RepoURL string
}

// Floors reports every require of args.Module, or of a module nested under
// its path, in every go.mod under args.Root.
//
// It scans a directory of repositories rather than one repository because a
// repository's own CI, run with GOWORK=off, already fails on an unpublished
// require inside itself. What nothing else catches is a sibling repository
// requiring a version that was never published.
//
// The walk skips what the go command skips — directories named vendor or
// testdata, and directories whose names begin with "." or "_" — so a fixture
// or a tool's own state directory is not reported as a requirer.
func Floors(args FloorsArgs) (floors []Floor, err error) {
	var root string
	var pending []module.Version
	var missing map[string]string

	floors = []Floor{}
	root, err = realDir(args.Root)
	if err != nil {
		goto end
	}
	err = filepath.WalkDir(root, func(path string, d fs.DirEntry, werr error) error {
		if werr != nil {
			return werr
		}
		if d.IsDir() {
			if path != root && skipDir(d.Name()) {
				return filepath.SkipDir
			}
			return nil
		}
		if d.Name() != "go.mod" {
			return nil
		}
		found, ferr := floorsIn(root, path, args.Module)
		floors = append(floors, found...)
		return ferr
	})
	if err != nil {
		goto end
	}
	sort.SliceStable(floors, func(i, j int) bool {
		if floors[i].GoMod != floors[j].GoMod {
			return floors[i].GoMod < floors[j].GoMod
		}
		return floors[i].Path < floors[j].Path
	})

	for _, f := range floors {
		if f.Version != placeholderVersion {
			pending = append(pending, module.Version{Path: f.Path, Version: f.Version})
		}
	}
	missing, err = resolve(pending)
	if err != nil {
		goto end
	}
	{
		repo := RepoFor(args.Module, args.RepoURL)
		tags := newRepoTags()
		for i := range floors {
			f := &floors[i]
			f.Upstream = StatePublished
			switch {
			case f.Version == placeholderVersion:
				f.Upstream = StatePlaceholder
			case missing[f.Path+"@"+f.Version] != "":
				f.Upstream, f.Detail = classify(repo, tags, f.Path, f.Version)
			}
			f.State = f.Upstream
			if f.Replacement != "" {
				f.State = StateReplaced
			}
		}
	}
end:
	return floors, err
}

func skipDir(name string) bool {
	return name == "vendor" || name == "testdata" ||
		strings.HasPrefix(name, ".") || strings.HasPrefix(name, "_")
}

// floorsIn reads one go.mod's requires of target or a module under it, noting
// any the same go.mod replaces. Their states are left for Floors to resolve
// together.
func floorsIn(root, goMod, target string) (floors []Floor, err error) {
	var f *modfile.File
	var rel, requirer string

	f, err = parseGoMod(goMod)
	if err != nil {
		goto end
	}
	rel, err = filepath.Rel(root, goMod)
	if err != nil {
		goto end
	}
	if f.Module != nil {
		requirer = f.Module.Mod.Path
	}
	for _, r := range f.Require {
		p := r.Mod.Path
		if p != target && !strings.HasPrefix(p, target+"/") {
			continue
		}
		fl := Floor{Requirer: requirer, GoMod: filepath.ToSlash(rel), Path: p, Version: r.Mod.Version, Indirect: r.Indirect}
		fl.Replacement = replacement(f, r.Mod)
		floors = append(floors, fl)
	}
end:
	return floors, err
}

// replacement is what f replaces mod with, or "" when it does not. A replace
// with no version on its left side covers every version.
func replacement(f *modfile.File, mod module.Version) string {
	for _, r := range f.Replace {
		if r.Old.Path != mod.Path || (r.Old.Version != "" && r.Old.Version != mod.Version) {
			continue
		}
		if r.New.Version == "" {
			return r.New.Path
		}
		return r.New.Path + "@" + r.New.Version
	}
	return ""
}
