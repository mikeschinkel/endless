// Package releases declares the project's `releases` opt-in (E-2687) and reads
// it for Go's callers.
//
// Releasing is offered, not owned: a project that turns `releases` on gets the
// `release` task type wired into its workflow — `task add` joins new `now`
// work to an open release, and its guides and handoffs describe releases. A
// project that leaves it off or unset sees none of that. The key is a
// top-level opt-in in the project's own `.endless/config.json`:
//
//	{"releases": "on"}
//
// Project-only: whether a project releases is that project's decision, so a
// user's machine file cannot turn it on for every project at once.
//
// Python reads the same key with config.project_releases_on; the two must
// agree, because the Python spawn handoff and the Go claim handoff render the
// same release text from it.
package releases

import (
	"github.com/mikeschinkel/go-dt"

	"github.com/mikeschinkel/endless/internal/config"
	"github.com/mikeschinkel/endless/internal/settings"
)

// EnabledSetting is the opt-in's key.
const EnabledSetting settings.ID = "releases"

// Releases declares the `releases` key.
type Releases struct{}

// Settings declares the `releases` opt-in. Not suggestable: releasing is a
// workflow a project adopts on purpose, often well after it starts (at its
// first alpha, say), not a setting doctor should push on every project.
func (Releases) Settings() []settings.Setting {
	return []settings.Setting{{
		ID:      EnabledSetting,
		Feature: "releases",
		Files:   settings.ProjectFile,
		Kind:    settings.OptInKind,
		Default: settings.OffText,
	}}
}

var _ settings.Provider = Releases{}

func init() {
	settings.Register(Releases{}.Settings()...)
}

// Enabled reports whether the project rooted at root has `releases` on. An
// absent, unset or unreadable value is off: a project hears about releases
// only once it has said it wants them.
func Enabled(root string) bool {
	cfg, err := config.LoadProject(dt.DirPath(root))
	if err != nil || cfg == nil {
		return false
	}
	o, err := settings.ParseOptIn(string(cfg.Releases))
	return err == nil && o.IsOn()
}
