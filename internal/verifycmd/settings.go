package verifycmd

import (
	"github.com/mikeschinkel/endless/internal/settings"
)

// TargetsSetting maps each remote verify target a suite may declare to the SSH
// destination this user reaches it at (E-2756). Machine file only: a
// destination is one person's machine (see config.Verify).
const TargetsSetting settings.ID = "verify.targets"

// Targets declares the verify settings.
type Targets struct{}

// Settings declares verify.targets.
func (Targets) Settings() []settings.Setting {
	return []settings.Setting{{
		ID:      TargetsSetting,
		Feature: "verify",
		Files:   settings.MachineFile,
		Kind:    settings.MapKind,
		Default: "{}",
	}}
}

var _ settings.Provider = Targets{}

func init() {
	settings.Register(Targets{}.Settings()...)
}
